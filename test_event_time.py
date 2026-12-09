"""Schema, event dates, retrieval and new extraction contract (offline)."""
import json
import sqlite3
import tempfile
from datetime import date
from pathlib import Path
from unittest.mock import patch

from backend.database import init_db, get_connection, db_day_memories, db_list_memories, db_store_memory, db_get_memory, export_snapshot
from backend.memory.event_time import validate_fields, matches_day
from backend.memory.models import MemoryValidationError
from backend.memory.pipeline import make_search_record
from backend.memory.fingerprint import memories_fingerprint
from backend.memory.retrieval import hybrid_search
from backend.memory.extraction import extract_with_model
from backend.diary.repository import DiaryRepository
from backend.diary.models import GeneratedDiary
from backend.model_router import ModelRouter

U = 'U'; T = '2026-12-04T12:00:00+08:00'

def raises(error, fn):
    try:
        fn()
    except error:
        return
    raise AssertionError(f'Expected {error.__name__}')

def main():
    with tempfile.TemporaryDirectory() as tmp, patch('backend.memory.pipeline.safe_embedding',return_value=([1.,0.],'mock-test')), patch('backend.memory.retrieval.safe_embedding',return_value=([1.,0.],'mock-test')):
        db=str(Path(tmp)/'test.db'); init_db(db)
        with get_connection(db) as c:
            for u in (U,'OTHER'):
                c.execute('INSERT INTO users VALUES (?,?,?,?,?,1)',(u,u+'@example.com',u,'hash',T))
            columns={r['name']:r['pk'] for r in c.execute('PRAGMA table_info(memories)')}
            assert set(columns)=={'id','user_id','logical_id','version','content','kind','status','recorded_at'}
            assert columns['id']==1 and not columns['user_id']
            assert not c.execute("SELECT 1 FROM sqlite_master WHERE name='memory_recurrences'").fetchone()
        def seed(mid,content,kind,rule=None,user=U):
            m=dict(validate_fields(dict(content=content,kind=kind,event_time=rule)),id=mid,logical_id='L'+mid,recorded_at=T)
            db_store_memory(db,user,m,make_search_record(m))
            return db_get_memory(db,user,mid)
        once=seed('M1','午餐吃麵','event',{'start_date':'2026-12-04'})
        week=seed('M2','星期三下午上課','event',{'start_date':'2026-11-30','frequency':'WEEKLY','weekdays_json':[3],'interval_value':2,'end_date':'2026-12-30'})
        month=seed('M3','每月31日整理帳目','event',{'start_date':'2026-10-01','frequency':'MONTHLY','day_of_month':31})
        state=seed('M4','不喜歡吃番茄','status')
        assert state['event_time'] is None
        for day,expected in [('2026-12-04',{'M1'}),('2026-12-02',{'M2'}),('2026-12-09',set()),('2026-12-16',{'M2'}),('2026-12-30',set()),('2026-12-31',{'M3'}),('2026-11-30',set())]:
            assert {m['id'] for m in db_day_memories(db,U,day)}==expected,day
        raises(MemoryValidationError,lambda:validate_fields({'content':'無日期','kind':'event'}))
        raises(MemoryValidationError,lambda:validate_fields({'content':'偏好','kind':'status','event_time':{'start_date':'2026-12-04'}}))
        raises(MemoryValidationError,lambda:validate_fields({'content':'錯誤日期','kind':'event','event_time':{'start_date':'2026-02-30'}}))
        raises(MemoryValidationError,lambda:validate_fields({'content':'錯誤週期','kind':'event','event_time':{'start_date':'2026-12-04','frequency':'WEEKLY','weekdays_json':[8]}}))
        raises(sqlite3.IntegrityError,lambda:seed('M1','別的使用者','status',user='OTHER'))
        with get_connection(db) as c:
            for mid in ('M1','M4'):
                raises(sqlite3.IntegrityError,lambda:c.execute('INSERT INTO event_time(id,user_id,memory_id,start_date) VALUES (?,?,?,?)',('X'+mid,U,mid,'2026-12-04')))
            raises(sqlite3.IntegrityError,lambda:c.execute("UPDATE memories SET kind='status' WHERE id='M1'"))
            raises(sqlite3.IntegrityError,lambda:c.execute('INSERT INTO event_time(id,user_id,memory_id,start_date) VALUES (?,?,?,?)',('X', 'OTHER','M1','2026-12-04')))
            assert not c.execute('PRAGMA foreign_key_check').fetchall()
        assert len(db_list_memories(db,U))==4
        assert len(export_snapshot(db,U)['event_time'])==3
        for ranking in ('vector','rrf'):
            hits=hybrid_search(db,'午餐',mode='at_date',query_date='2026-12-04',user_id=U,ranking=ranking)
            assert {m['id'] for m in hits}=={'M1','M4'}
        hits=hybrid_search(db,'午餐吃麵',mode='at_date',query_date='2026-12-04',user_id=U,ranking='bm25')
        assert hits[0]['id']=='M1'
        assert hybrid_search(db,'上課',mode='at_date',query_date='2026-12-09',user_id=U,ranking='bm25')==[]
        assert memories_fingerprint([once])!=memories_fingerprint([dict(once,event_time={'start_date':'2026-12-05'})])
        assert memories_fingerprint([once])==memories_fingerprint([dict(once,id='different',event_time={'start_date':'2026-12-04'})])
        diary=DiaryRepository(db)
        d=diary.save(U,date(2026,12,4),GeneratedDiary('午餐','午餐吃麵',['M1']),expected_revision=0)
        assert d['source_hash']==diary.fingerprint(U,date(2026,12,4))
        # Change date directly only for testing fingerprint sensitivity.
        with get_connection(db) as c:c.execute("UPDATE event_time SET start_date='2026-12-05', start_at_utc='2026-12-04T16:00:00+00:00', end_at_utc='2026-12-05T16:00:00+00:00' WHERE memory_id='M1'")
        assert d['source_hash']!=diary.fingerprint(U,date(2026,12,4))
        assert not db_day_memories(db,U,'2026-12-04')
        parsed=extract_with_model('今天午餐吃麵',lambda *a,**kw:json.dumps({'facts':[{'content':'午餐吃麵','kind':'event','event_time':{'start_date':'2026-12-04'},'source_quote':'今天午餐吃麵','source_index':0}]}))
        assert parsed.facts[0].event_time.start_date=='2026-12-04'
        # Non-mock chat must serialize the new memory contract.
        router=ModelRouter('ollama','test')
        with patch.object(router,'_run_agent',return_value='ok') as agent, patch('backend.model_router.hybrid_search',return_value=[state]):
            assert router.generate([],'番茄',db_path=db,user_id=U)=='ok'
            assert '不喜歡吃番茄' in agent.call_args.args[2][0]['content']
        print('PASS: eight fields, global PK, event-only 1:1, date rules, retrieval, fingerprint, extraction schema, chat serialization')

if __name__=='__main__':main()
