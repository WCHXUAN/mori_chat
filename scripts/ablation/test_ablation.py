"""Assertions on treatment routing and DB state using scripted responses."""
import os,tempfile
from pathlib import Path
from .run import C_GROUPS,D_GROUPS,run_c,run_d,Meter,mock_for,run_probes
from .cases import C_CASES,D_CASES
from .score import c_score,d_score

def main():
    os.environ['EMBEDDING_PROVIDER']='mock'
    case=C_CASES[1]
    with tempfile.TemporaryDirectory() as tmp:
        for group,(ex,ev,source) in C_GROUPS.items():
            m=Meter(fixture=mock_for(case,'C'))
            db=str(Path(tmp)/(group+'.db'));r=run_c(db,case,group,m)
            assert not r['error']
            assert m.calls[0]['has_context']==ex
            evaluator=[x for x in m.calls if x['task']=='evaluator']
            if ex and source:
                assert len(evaluator)==1 and bool(evaluator[0]['context_count'])==ev
                assert evaluator[0]['source_count']==(2 if ev else 1)
            else:assert not evaluator
            if group=='C3':
                assert c_score(dict(r,gold=case,experiment='C',group=group,case=case['id'],repeat=0),{})['tp']==1
                assert run_probes(db,'C',case,m)[0].get('answer')
        # Source-off vs source-on, on a direct but trivial fact.
        case=C_CASES[6]
        for group,n in [('C3',0),('C4',1)]:
            m=Meter(fixture=mock_for(case,'C'));r=run_c(str(Path(tmp)/(group+'trivial.db')),case,group,m)
            assert len(r['rows'])==n and not r['error']
        for group in D_GROUPS:
            for case in D_CASES:
                m=Meter(fixture=mock_for(case,'D'))
                r=run_d(str(Path(tmp)/(group+case['id']+'.db')),case,group,m)
                assert len(m.calls)==1
                assert m.calls[0]['candidate_count']==(0 if group=='D0' else 2)
                if group=='D1':
                    import json
                    assert all(x['relation'] in ('duplicate','independent') for x in json.loads(m.calls[0]['output'])['comparisons'])
                score=d_score(dict(r,gold=case));rel=case['relation']
                expected='added' if group=='D0' else 'duplicate' if rel=='duplicate' else 'added' if group=='D1' or rel=='independent' else 'conflict' if group=='D2' or rel=='conflict' else 'corrected' if rel=='correction' else 'updated'
                assert r['outcome']['status']==expected,(group,case['id'],r)
                assert score['unrelated_retained']==1
                if group=='D3':assert score['correct']==1
                if group=='D2':assert score['safe']==1
    print('PASS: independent context switches, semantic verification ablation, D0-D3 commit policies, gold scoring, read-only probe')
if __name__=='__main__':main()
