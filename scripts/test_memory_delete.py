"""Manual deletion, dependency cleanup and isolation (no external service)."""
import tempfile
from pathlib import Path
from unittest.mock import patch
from backend.database import init_db, get_connection, VersionConflict, db_list_memories, db_fetch_memory_search_rows
from backend.memory.service import MemoryService
from backend.memory.repository import MemoryRepository
from backend.memory.models import SourceRef, MemoryValidationError
from backend.diary.repository import DiaryRepository
from backend.diary.models import GeneratedDiary
from backend.diary.service import saved_diary
from scripts.test_memory_service import U, DAY, T, fields, complete


def main():
    with tempfile.TemporaryDirectory() as tmp, patch('backend.memory.pipeline.safe_embedding',return_value=([1.,0.],'mock-test')):
        db=str(Path(tmp)/'test.db'); init_db(db)
        with get_connection(db) as c:
            for u in (U,'OTHER'):
                c.execute('INSERT INTO users VALUES (?,?,?,?,?,1)',(u,u+'@example.com',u,'hash',T))
                c.execute('INSERT INTO conversations VALUES (?,?,?)',('S'+u,u,T))
                for i,text in enumerate(['咖哩飯','牛肉麵','茶'],1):
                    c.execute('INSERT INTO messages(id,user_id,session_id,role,text,sent_at) VALUES (?,?,?,?,?,?)',(str(i),u,'S'+u,'user',text,T))
        repo=MemoryRepository(db); svc=MemoryService(repo,complete); diary=DiaryRepository(db)
        def add(u,v,i,relation='午餐'):
            return svc.add_memory(u,fields(v,relation),[SourceRef('message',str(i))])
        a=add(U,'咖哩飯',1); other=add('OTHER','咖哩飯',1)
        d=diary.save(U,DAY,GeneratedDiary('午餐','吃咖哩飯',[a.memory_id]),expected_revision=0)
        b=add(U,'牛肉麵',2); assert b.status=='conflict'
        def forbidden(u,mid,error):
            try: repo.delete_memory(u,mid)
            except error: return
            raise AssertionError('unexpected deletion')
        forbidden('OTHER',a.memory_id,MemoryValidationError)
        forbidden(U,a.memory_id,VersionConflict)
        assert repo.get_review(U,b.review_id)['status']=='open'
        # Deleting a pending memory dismisses its conflict; the current one survives.
        assert svc.delete_memory(U,b.memory_id)['deleted_reviews']==1
        assert repo.list_reviews(U)==[]
        assert db_list_memories(db,U)[0]['id']==a.memory_id
        # A historical version of the same logical memory also disappears.
        with get_connection(db) as c:
            old=c.execute('SELECT * FROM memories WHERE id=?',(a.memory_id,)).fetchone()
            c.execute('INSERT INTO memories VALUES (?,?,?,?,?,?,?,?)',('OLD',U,old['logical_id'],2,'舊版本','status','historical',T))
        def no_model(*args,**kwargs): raise AssertionError('deletion must not call a model')
        result=MemoryService(repo,no_model).delete_memory(U,a.memory_id)
        assert result['deleted_count']==2 and result['affected_diaries']==1
        assert not db_list_memories(db,U) and not db_fetch_memory_search_rows(db,U)
        assert db_list_memories(db,'OTHER')[0]['id']==other.memory_id
        live=diary.get(U,DAY)
        assert live['content']==d['content'] and live['revision']==d['revision']+1 and live['memory_ids']==[]
        assert live['source_hash']==d['source_hash'] and saved_diary(db,U,DAY.isoformat())['needs_refresh']
        assert diary.history(U,d['diary_id'])
        with get_connection(db) as c:
            assert not c.execute('PRAGMA foreign_key_check').fetchall()
            for table in ('memory_sources','event_time','memory_search','diary_memories','memory_review_members'):
                assert not c.execute(f'SELECT 1 FROM {table} WHERE user_id=?',(U,)).fetchone(), table
            assert c.execute('SELECT COUNT(*) FROM messages WHERE user_id=?',(U,)).fetchone()[0]==3
        forbidden(U,a.memory_id,MemoryValidationError)
        print('PASS: deletion, logical chain, diary history, stale fingerprint, pending review, isolation, foreign keys, no LLM')

if __name__=='__main__': main()
