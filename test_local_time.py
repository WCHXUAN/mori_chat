"""Offline regression: client clocks, UTC events, relative-date prompt and diary edit."""
import json
import tempfile
import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch
from backend.chat import save_chat_turn
from backend.database import init_db, get_connection, db_list_memories, db_get_memory
from backend.temporal import chat_clock
from backend.memory.event_time import normalize_rule, event_local, matches_day
from backend.memory.models import MemoryValidationError
from backend.memory.pipeline import run_extraction_batch
from backend.memory.service import MemoryService
from backend.memory.repository import MemoryRepository
from backend.memory.prompts import EVALUATOR_SYSTEM_PROMPT, SOURCE_SYSTEM_PROMPT, CONFLICT_SYSTEM_PROMPT
from backend.model_router import ModelRouter
from backend.diary.editor import DiaryEditor
from backend.diary.repository import DiaryRepository
from backend.diary.models import GeneratedDiary
from backend.diary.generator import DiaryGenerator
from backend.diary.service import DiaryService
from backend.diary.prompts import EDIT_SYSTEM_PROMPT, SOURCE_MATCH_SYSTEM_PROMPT

U='TIME_TEST'; LOCAL='2026-12-06T00:30:00+08:00'; ZONE='Asia/Taipei'

def main():
    assert chat_clock(LOCAL,ZONE)==('2026-12-05T16:30:00+00:00',LOCAL,ZONE)
    for stamp,zone in [('2026-12-06T00:30:00',ZONE), (LOCAL,'America/New_York')]:
        try: chat_clock(stamp,zone)
        except ValueError: pass
        else: raise AssertionError('accepted invalid client timestamp')
    day=normalize_rule({'start_date':'2026-12-06','timezone':ZONE})
    assert day['start_at_utc']=='2026-12-05T16:00:00+00:00' and day['end_at_utc']=='2026-12-06T16:00:00+00:00'
    assert event_local(day)['precision']=='date'
    timed=normalize_rule({'start_date':'2026-12-06','local_time':'00:30','timezone':ZONE})
    assert timed['start_at_utc']=='2026-12-05T16:30:00+00:00'
    assert event_local(timed,'America/New_York')['local_start_at']=='2026-12-05T11:30:00-05:00'
    assert matches_day(timed,'2026-12-05','America/New_York') and not matches_day(timed,'2026-12-06','America/New_York')
    weekly=normalize_rule({'start_date':'2026-03-01','frequency':'WEEKLY','weekdays_json':[3],'local_time':'09:00','timezone':'America/New_York'})
    assert event_local(weekly,ZONE,'2026-03-04')['occurrences_on_query_date']==['2026-03-04T22:00:00+08:00']
    assert event_local(weekly,ZONE,'2026-03-11')['occurrences_on_query_date']==['2026-03-11T21:00:00+08:00']
    for stamp in [('2026-03-08','02:30'),('2026-11-01','01:30')]:
        try: normalize_rule({'start_date':stamp[0],'local_time':stamp[1],'timezone':'America/New_York'})
        except MemoryValidationError: pass
        else: raise AssertionError('ambiguous/nonexistent time accepted')
    with tempfile.TemporaryDirectory() as tmp, patch('backend.memory.pipeline.safe_embedding',return_value=([1.,0.],'mock-time')), patch('backend.diary.service.hybrid_search',return_value=[]):
        db=str(Path(tmp)/'time.db'); init_db(db)
        with get_connection(db) as c:
            c.execute('INSERT INTO users VALUES (?,?,?,?,?,1)',(U,'time@example.com','Time','hash','2026-12-01T00:00:00+00:00'))
        def reply(history,text,local,zone,previous):
            assert local==LOCAL and zone==ZONE and previous is None
            return '收到'
        text='昨天晚上八點去運動。'
        rows=save_chat_turn(db,text,str(uuid.uuid4()),user_id=U,local_sent_at=LOCAL,timezone_name=ZONE,timed_reply_generator=reply)
        msg=next(r for r in rows if r['role']=='user')
        assert msg['sent_at']=='2026-12-05T16:30:00+00:00' and msg['local_sent_at']==LOCAL
        assert msg['timezone']==ZONE
        repo=DiaryRepository(db)
        assert [m['id'] for m in repo.get_day_messages(U,date(2026,12,6))]==[msg['id']]
        assert not repo.get_day_messages(U,date(2026,12,5))
        prompt=ModelRouter._messages([msg],'接著聊','2026-12-06T01:30:00+08:00',ZONE)[0]['content']
        assert '3600 秒' in prompt and '2026-12-06T01:30:00+08:00' in prompt
        def complete(system,user,**kw):
            data=json.loads(user)
            if system in (SOURCE_SYSTEM_PROMPT,EVALUATOR_SYSTEM_PROMPT):
                s=data['sources'][0]
                if s['kind']=='message':
                    assert s['date']==LOCAL and s['timezone']==ZONE
                    assert data['candidate']['event_time']['start_at_utc']=='2026-12-05T12:00:00+00:00'
                else:
                    assert s['date']=='2026-12-05' and s['timezone']==ZONE
                    assert data['candidate']['event_time']['start_at_utc']=='2026-12-04T12:00:00+00:00'
                source_result={'supported':True,'reason':'固定驗證','evidence':[{'source_index':0,'quote':s['text']}]}
                if system==SOURCE_SYSTEM_PROMPT or not source_result['supported']:
                    return json.dumps(source_result)
            if system in (CONFLICT_SYSTEM_PROMPT,EVALUATOR_SYSTEM_PROMPT):
                conflict_result={'comparisons':[dict(index=m['index'],relation='independent',reason='不同事件') for m in data['candidates']], 'question':''}
                if system==EVALUATOR_SYSTEM_PROMPT:
                    conflict_result.update(source_result)
                return json.dumps(conflict_result)
            if system==EDIT_SYSTEM_PROMPT:
                assert data['date']=='2026-12-05' and data['timezone']==ZONE
                assert '以輸入 date 為基準' in system
                return json.dumps({'operations':[dict(action='add',reason='新事件',memory=dict(content='昨天晚上八點讀書。',kind='event',event_time={'start_date':'2026-12-04','local_time':'20:00'}))]})
            if system==SOURCE_MATCH_SYSTEM_PROMPT:
                return json.dumps({'matches':[]})
            raise AssertionError(system)
        service=MemoryService(MemoryRepository(db),complete)
        def extractor(prompt):
            target=json.loads(prompt)['targets'][0]
            assert target['local_sent_at']==LOCAL and target['timezone']==ZONE
            return {'facts':[dict(content='2026-12-05 晚上八點去運動。',kind='event',event_time={'start_date':'2026-12-05','local_time':'20:00'},source_index=0,source_quote=text)]}
        result=run_extraction_batch(db,U,extractor=extractor,memory_service=service)
        assert result['processed']==1 and result['stored']==1 and not result['error'],result
        memories=db_list_memories(db,U); assert len(memories)==1
        event=memories[0]
        assert event['event_time']['start_at_utc']=='2026-12-05T12:00:00+00:00'
        assert event['recorded_at'].endswith('+00:00')
        with get_connection(db) as c:
            assert c.execute('SELECT start_at_utc FROM event_time WHERE memory_id=?',(event['id'],)).fetchone()[0]==event['event_time']['start_at_utc']
        # Editing on a different real date still anchors relative expressions to the diary date.
        original=repo.save(U,date(2026,12,5),GeneratedDiary('日記','運動。',[event['id']]),expected_revision=0)
        diary_service=DiaryService(repo,DiaryGenerator(complete),editor=DiaryEditor(complete),memory_service=service)
        edited=diary_service.edit_diary(U,original['diary_id'],'昨天晚上八點讀書。')
        added=next(op for op in edited['memory_changes'] if op['action']=='add')
        stored=db_get_memory(db,U,added['new_memory_id'])
        assert stored['event_time']['start_at_utc']=='2026-12-04T12:00:00+00:00' and stored['recorded_at'].endswith('+00:00')
        # Test chatbot's pre-retrieved memory in current user zone.
        router=ModelRouter('ollama','test')
        with patch.object(router,'_run_agent',return_value='ok') as agent, patch('backend.model_router.hybrid_search',return_value=[event]):
            router.generate([],'運動',db_path=db,user_id=U,local_sent_at='2026-12-06T00:30:00-05:00',timezone_name='America/New_York')
            assert '2026-12-05T07:00:00-05:00' in agent.call_args.args[2][0]['content']
        print('PASS: client local/UTC, midnight diary grouping, elapsed, chat extraction local anchor, UTC storage, diary relative-date anchor, chatbot local presentation, DST recurrence and ambiguity')

if __name__=='__main__': main()
