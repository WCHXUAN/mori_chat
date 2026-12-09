"""Regression tests for the supplied target-only context dataset."""
import os
import tempfile
from collections import Counter
from pathlib import Path

from .cases import C_CASES, PILOT_C_CASES, DESIGNED_C_CASES, D_CASES
from .designed_cases import SOURCE, build_cases
from .run import C_GROUPS, Meter, mock_for, run_c, probe_specs
from .score import designed_score, report


def main():
    cases=DESIGNED_C_CASES
    assert len(PILOT_C_CASES)==10 and len(C_CASES)==90 and len(D_CASES)==8
    assert len(cases)==80 and len({c['id'] for c in C_CASES})==90
    assert Counter(c['expression'] for c in cases)=={'direct':40,'contextual':40}
    assert Counter(c['background_id'] for c in cases)=={f'B{i:02d}':4 for i in range(1,21)}
    assert sum(len(c['gold']) for c in cases)==88
    text=SOURCE.read_text(encoding='utf-8-sig');lines=text.splitlines()
    assert build_cases(text)==cases
    for c in cases:
        a,b=c['source_lines']
        assert lines[c['background_line']-1]==c['background']
        assert [('U:' if role=='user' else 'A:')+text for role,text in [*c['history'],('user',c['target'])]]==lines[a-1:b]
        assert len(c['history'])==(2 if c['expression']=='direct' else 4)
        assert probe_specs('C',c)[0][0]==c['probe_question']
    assert sum(len(c['history'])+1 for c in cases)==320
    try: build_cases(text.replace('A:加了哪些配料？','X:加了哪些配料？',1))
    except ValueError: pass
    else: raise AssertionError('invalid format accepted')

    # Combined background can be represented by separate or combined memory rows.
    c=next(c for c in cases if c['background_id']=='B14')
    row={'id':'r1','status':'current','kind':'status','content':'使用者'+c['background'],'event_time':None}
    event={'id':'r2','status':'current','kind':'event','content':'使用者去朋友家作客','event_time':None}
    base={'experiment':'C','group':'C3','case':c['id'],'repeat':0,'gold':c,'provider':'smoke','summary':{'rejections':{}},'calls':[],'error':None}
    r=dict(base,rows=[row,event]);score=designed_score(r,{})
    assert score['target_matched']==2 and score['full_background']==1 and score['unmatched_current_rows']==1
    assert 'fp' not in score and 'precision' not in score
    a={(f"C/C3/{c['id']}/0",'r1'):{'gold_keys':['cat_love'],'unsupported':False,'trivial':False}}
    assert designed_score(r,a)['partial_background']==1
    failed=dict(base,case='test_failure',error='synthetic failure')
    result=report([r,failed]);m=result['designed_groups']['C3']
    assert m['target_recall']==1 and m['target_recall_all_runs']==.5 and m['error_rate']==.5
    assert not result['groups'] and 'precision' not in m

    # Observe actual prompt boundaries without contacting an API.
    os.environ['EMBEDDING_PROVIDER']='mock'
    c=dict(cases[2],background='OFFLINE_GOLD_SENTINEL',gold_review_note='OFFLINE_AUDIT_SENTINEL')
    fixture=mock_for(c,'C')
    def checked(system,user,**kw):
        assert 'OFFLINE_GOLD_SENTINEL' not in system+user and 'OFFLINE_AUDIT_SENTINEL' not in system+user
        return fixture(system,user,**kw)
    with tempfile.TemporaryDirectory() as tmp:
        for group in C_GROUPS:
            meter=Meter(fixture=checked)
            r=run_c(str(Path(tmp)/(group+'.db')),c,group,meter)
            assert not r['error']
            assert meter.calls[0]['has_context']==C_GROUPS[group][0]
    print('PASS: 80 dialogues preserved verbatim; gold isolation; compound target scoring; additional events not false positives; all C treatments')

if __name__=='__main__':main()
