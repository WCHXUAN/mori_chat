"""Validate one-request evaluator protocol and fail-closed semantics."""
import json
from backend.memory.evaluator import MemoryEvaluator
from backend.memory.models import MemoryValidationError
from backend.memory.prompts import EVALUATOR_SYSTEM_PROMPT
from backend.memory.event_time import validate_fields


def main():
    query = dict(vector_json='[1,0]', dimension=2, embedding_model='mock-test')
    candidate = validate_fields(dict(content='喜歡番茄', kind='status'))
    current = [dict(query, id=f'M{i}', kind='status', content=f'舊狀態{i}', event_time=None,
                    vector_json=json.dumps([1, i])) for i in range(8)]
    sources = [dict(kind='message', text='最近開始喜歡番茄了', date='2026-12-07T15:30:00+08:00', timezone='Asia/Taipei')]
    calls = []
    def evaluate(reply=None, *, existing=current, conflict_with=None, before_content=None):
        calls.clear()
        def complete(system, user, **kwargs):
            assert system == EVALUATOR_SYSTEM_PROMPT
            p = json.loads(user)
            calls.append(p)
            assert p['sources'] == sources
            assert p['candidate'] == candidate
            assert p['conflict_with'] == (4 if conflict_with else None)
            schema = kwargs['response_format']['json_schema']['schema']
            assert schema['properties']['comparisons']['maxItems'] == len(p['candidates'])
            assert all('id' not in r for r in p['candidates'])
            assert p['before_content'] == before_content
            out = dict(supported=True, reason='supported',
                       evidence=[dict(source_index=0, quote='喜歡番茄')],
                       comparisons=[dict(index=r['index'], relation='independent', reason='test') for r in p['candidates']], question='')
            if reply is not None:
                out = reply(out)
            return json.dumps(out)
        try:
            return MemoryEvaluator(complete).evaluate(candidate, query, existing, sources,
                conflict_with=conflict_with, before_content=before_content)
        finally:
            assert len(calls) == 1, calls

    assert evaluate(existing=[])[:2] == (True, 'supported')
    assert calls[0]['candidates'] == []
    assert evaluate()[3:6] == ([], [], {})
    assert [r['content'] for r in calls[0]['candidates']] == [f'舊狀態{i}' for i in range(5)]
    evaluate(conflict_with='M7', before_content='之前的日記')
    assert [r['content'] for r in calls[0]['candidates']] == [f'舊狀態{i}' for i in (0,1,2,3,7)]
    assert evaluate(lambda out: dict(supported=False, reason='不支持')) == (False, '不支持', [], [], [], {}, '')

    def reject(reply):
        try:
            evaluate(reply)
        except MemoryValidationError:
            return
        raise AssertionError('invalid model response accepted')

    reject(lambda out: dict(out, evidence=[dict(source_index=0, quote='不存在的引文')]))
    reject(lambda out: dict(out, evidence=[]))
    reject(lambda out: dict(out, comparisons=out['comparisons'][:-1]))
    reject(lambda out: dict(out, comparisons=[*out['comparisons'], out['comparisons'][0]]))
    reject(lambda out: dict(out, comparisons=[dict(out['comparisons'][0], index=99), *out['comparisons'][1:]]))
    reject(lambda out: dict(out, comparisons=[dict(out['comparisons'][0], index=True), *out['comparisons'][1:]]))
    reject(lambda out: dict(out, comparisons=[dict(out['comparisons'][0], index=-1), *out['comparisons'][1:]]))
    reject(lambda out: dict(out, comparisons=[dict(out['comparisons'][0], memory_id='M0'), *out['comparisons'][1:]]))
    assert evaluate(lambda out: dict(out, comparisons=[dict(index=r['index'],relation=r['relation']) for r in reversed(out['comparisons'])]))[3:6] == ([], [], {})
    reject(lambda out: dict(out, supported='true'))
    reject(lambda out: None)
    def modify(out, quote='最近開始喜歡番茄', both=False):
        out['comparisons'][0].update(relation='update', source_index=0, quote=quote)
        if both:
            out['comparisons'][1].update(relation='conflict')
        return out
    assert evaluate(modify)[5]['M0']['decision'] == 'updated'
    invalid = evaluate(lambda out: modify(out, quote='不存在的證據'))
    assert invalid[4] == ['M0'] and not invalid[5]
    mixed = evaluate(lambda out: modify(out, both=True))
    assert set(mixed[4]) == {'M0','M1'} and not mixed[5]

    def unavailable(*args, **kwargs):
        raise RuntimeError('simulated rate limit')
    try:
        MemoryEvaluator(unavailable).evaluate(candidate, query, current, sources)
    except RuntimeError as exc:
        assert str(exc) == 'simulated rate limit'
    else:
        raise AssertionError('provider failure swallowed')
    print('PASS: one evaluator call, empty/Top-5/explicit predecessor, source quotes, complete unique indices, conservative replacement, provider error propagation')


def test_adapter_schema():
    """Verify the real evaluator -> router -> adapter path with an offline SDK client."""
    from unittest.mock import patch
    from backend.model_router import ModelRouter
    from backend.models import OpenRouterAdapter
    from scripts.test_unified_adapter import Client
    query = dict(vector_json='[1,0]', dimension=2, embedding_model='mock-test')
    candidate = validate_fields(dict(content='喜歡番茄', kind='status'))
    old = dict(query, id='MEM_abc123', kind='status', content='不喜歡番茄', event_time=None)
    source = dict(kind='message', text='最近開始喜歡番茄了')
    result = dict(supported=True, reason='supported', evidence=[dict(source_index=0,quote='喜歡番茄')],
                  comparisons=[dict(index=0,relation='update',reason='changed',source_index=0,quote=source['text'])], question='')
    client = Client(content=json.dumps(result,ensure_ascii=False))
    router = ModelRouter('openrouter')
    router.adapters[f'openrouter:{router.model}'] = OpenRouterAdapter(router.model,client=client)
    with patch.dict('os.environ', {'OPENROUTER_STRUCTURED_OUTPUT':'schema'}):
        evaluated = MemoryEvaluator(router.complete).evaluate(candidate,query,[old],[source])
    assert evaluated[5]['MEM_abc123']['decision']=='updated'
    assert len(client.calls)==1
    call=client.calls[0]
    schema=call['response_format']['json_schema']['schema']
    comparison=schema['properties']['comparisons']['items']
    assert comparison['properties']['index']['enum']==[0]
    assert 'memory_id' not in comparison['properties']
    assert 'MEM_abc123' not in json.dumps(call['messages'])
    print('PASS: Evaluator -> ModelRouter -> OpenRouterAdapter native JSON Schema, index-to-ID mapping')


if __name__ == '__main__':
    main()
    test_adapter_schema()
