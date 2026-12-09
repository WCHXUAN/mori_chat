"""Small offline unit tests; no full experiment or external API."""
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace as NS
from .cases import C_CASES
from .model_judge import evaluate, validate
from .score import report

class Fake:
    def __init__(self):self.calls=0
    def chat(self,messages,**kw):
        self.calls+=1
        data=json.loads(messages[-1]['content']);assert 'group' not in data and 'run' not in data
        schema=kw['response_format']['json_schema'];assert schema['name']=='ablation_judge_'+data['task']
        if data['task']=='memory':
            assert schema['schema']['properties']['gold_indices']['items']['enum']==[0]
            result=dict(gold_indices=[0],unsupported=False,trivial=False,reason='semantic paraphrase')
        else:result=dict(correct=True,reason='matches rubric')
        return NS(choices=[NS(finish_reason='stop',message=NS(content=json.dumps(result)))],usage=NS(prompt_tokens=10,completion_tokens=5),model='fake',system_fingerprint='fixture')

def main():
    case=C_CASES[10];r=dict(experiment='C',group='C3',case=case['id'],repeat=1,provider='fixture',gold=case,rows=[dict(id='x',content='香菜是使用者不會食用的配料',kind='status',status='current',event_time=None)],summary={'rejections':{}},calls=[],probes=[dict(question='我吃什麼配料？',rubric='不吃香菜',answer='你不吃香菜')])
    with tempfile.TemporaryDirectory() as tmp:
        fake=Fake();opts=dict(provider='openrouter',model='test',cache_path=Path(tmp)/'cache.jsonl',adapter=fake)
        labels,stats=evaluate([r],{},**opts);assert stats['requests']==2 and fake.calls==2
        base=report([r]);scored=report([r],labels)
        assert base['designed_groups']['C3']['target_recall']==0
        assert scored['designed_groups']['C3']['target_recall']==1 and scored['designed_groups']['C3']['answer_accuracy']==1
        assert stats['prompt_tokens']==20 and stats['completion_tokens']==10
        run=f"C/C3/{case['id']}/1"
        labels,stats=evaluate([r],{(run,'x'):{'gold_key':None}},**opts)
        assert stats['cache_hits']==2 and fake.calls==2
        assert report([r],labels)['designed_groups']['C3']['target_recall']==0
        assert labels[(run,'x')]['unsupported'] is False
        for invalid in ([True],['0'],[1],[0,0]):
            try:validate('memory',dict(gold_indices=invalid,unsupported=False,trivial=False,reason='bad'),1)
            except ValueError:pass
            else:raise AssertionError(invalid)
        try:evaluate([dict(r,provider='smoke')],{},**opts)
        except ValueError:pass
        else:raise AssertionError('smoke must not be judged')
    print('model judge tests passed')
if __name__=='__main__':main()
