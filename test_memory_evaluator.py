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
            assert p['conflict_with'] == conflict_with
            assert p['before_content'] == before_content
            out = dict(supported=True, reason='supported',
                       evidence=[dict(source_index=0, quote='喜歡番茄')],
                       comparisons=[dict(memory_id=r['id'], relation='independent', reason='test') for r in p['candidates']], question='')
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
    assert [r['id'] for r in calls[0]['candidates']] == ['M0','M1','M2','M3','M4']
    evaluate(conflict_with='M7', before_content='之前的日記')
    assert [r['id'] for r in calls[0]['candidates']] == ['M0','M1','M2','M3','M7']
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
    reject(lambda out: dict(out, comparisons=[dict(out['comparisons'][0], memory_id='other-user'), *out['comparisons'][1:]]))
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
    print('PASS: one evaluator call, empty/Top-5/explicit predecessor, source quotes, complete unique IDs, conservative replacement, provider error propagation')


if __name__ == '__main__':
    main()
