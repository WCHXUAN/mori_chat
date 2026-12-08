"""Auto correction/update tests using deterministic LLM responses."""
import json
import tempfile
from datetime import date
from pathlib import Path
from unittest.mock import patch
from backend.database import get_connection, init_db
from backend.memory.models import SourceRef, MemoryValidationError
from backend.memory.repository import MemoryRepository
from backend.memory.service import MemoryService
from backend.memory.prompts import EVALUATOR_SYSTEM_PROMPT, SOURCE_SYSTEM_PROMPT, CONFLICT_SYSTEM_PROMPT
from backend.diary.repository import DiaryRepository
from backend.diary.models import GeneratedDiary
from backend.diary.service import saved_diary, DiaryService
from backend.diary import DiaryGenerator, DiaryEditor
from test_diary_flow import FixedModel, seed, EDITED, U, DAY, rows, mock_extractor


def embed(m):
    from backend.memory.pipeline import make_search_record
    with patch('backend.memory.pipeline.safe_embedding',return_value=([1.,0.],'mock-test')):
        return make_search_record(m)


def test_chat(db):
    init_db(db)
    t='2026-12-04T12:00:00+08:00'
    texts=['午餐吃咖哩飯','午餐吃牛肉麵，剛才說錯了','不喜歡番茄','最近改成喜歡番茄','午餐吃拉麵','午餐吃炒飯，剛才說錯了']
    with get_connection(db) as c:
        c.execute('INSERT INTO users VALUES (?,?,?,?,?,1)',(U,'auto@example.com','test','hash',t))
        c.execute('INSERT INTO conversations VALUES (?,?,?)',('S',U,t))
        for i,text in enumerate(texts):
            c.execute('INSERT INTO messages(id,user_id,session_id,role,text,sent_at) VALUES (?,?,?,?,?,?)',(str(i),U,'S','user',text,t))
    calls=[]
    def complete(system,user,**kw):
        calls.append(system)
        p=json.loads(user); candidate=p['candidate']['content']
        if system in (SOURCE_SYSTEM_PROMPT,EVALUATOR_SYSTEM_PROMPT):
            text=p['sources'][0]['text']
            source_result=dict(supported=candidate in text,reason='test',evidence=[dict(source_index=0,quote=candidate)])
            if system==SOURCE_SYSTEM_PROMPT or not source_result['supported']:
                return json.dumps(source_result)
        assert system in (CONFLICT_SYSTEM_PROMPT,EVALUATOR_SYSTEM_PROMPT)
        comparisons=[]
        for old in p['candidates']:
            rel='independent'; quote=''
            if old['kind']==p['candidate']['kind']:
                if old['content']==candidate: rel='duplicate'
                elif candidate=='午餐吃牛肉麵': rel='correction';quote='剛才說錯了'
                elif candidate=='喜歡番茄': rel='update';quote='最近改成喜歡番茄'
                elif candidate=='午餐吃炒飯': rel='correction';quote='不在來源中的證據'
                else: rel='conflict'
            comparisons.append(dict(memory_id=old['id'],relation=rel,reason='test',source_index=0,quote=quote))
        conflict_result=dict(comparisons=comparisons,question='哪筆正確？')
        if system==EVALUATOR_SYSTEM_PROMPT:
            conflict_result.update(source_result)
        return json.dumps(conflict_result)
    repo=MemoryRepository(db);svc=MemoryService(repo,complete,embed=embed); diary=DiaryRepository(db)
    def add(i,content,kind='event'):
        f=dict(content=content,kind=kind)
        if kind=='event':f['event_time']={'start_date':DAY.isoformat()}
        before_calls=len(calls)
        try:
            return svc.add_memory(U,f,[SourceRef('message',str(i))])
        finally:
            assert calls[before_calls:]==[EVALUATOR_SYSTEM_PROMPT], calls[before_calls:]
    assert add(0,'不存在').status=='unsupported'
    a=add(0,'午餐吃咖哩飯'); assert a.status=='added'
    s=add(2,'不喜歡番茄','status'); assert s.status=='added'
    d=diary.save(U,DAY,GeneratedDiary('日記','午餐吃咖哩飯。不喜歡番茄。',[a.memory_id,s.memory_id]),expected_revision=0)
    # Invalid evaluator output must never reach a write transaction.
    before=rows(db)
    with patch.object(svc.evaluator,'complete',return_value='not JSON') as invalid:
        try:
            svc.add_memory(U,dict(content='午餐吃牛肉麵',kind='event',event_time={'start_date':DAY.isoformat()}),[SourceRef('message','1')])
        except MemoryValidationError:
            pass
        else:
            raise AssertionError('invalid response accepted')
        assert invalid.call_count==1
    assert rows(db)==before and diary.get(U,DAY)['revision']==1
    # Failure after state transition must roll back everything.
    with patch.object(repo,'_move_diary_links',side_effect=RuntimeError('rollback')):
        try:add(1,'午餐吃牛肉麵');raise AssertionError('expected rollback')
        except RuntimeError:pass
    assert rows(db)==before and diary.get(U,DAY)['revision']==1
    b=add(1,'午餐吃牛肉麵'); assert b.status=='corrected' and b.review_id is None
    n=add(3,'喜歡番茄','status'); assert n.status=='updated' and n.review_id is None
    r=rows(db)
    for old,new,status in [(a,b,'corrected'),(s,n,'historical')]:
        assert r[old.memory_id]['status']==status and r[new.memory_id]['status']=='current'
        assert r[old.memory_id]['logical_id']==r[new.memory_id]['logical_id']
        assert r[new.memory_id]['version']==2
    live=diary.get(U,DAY)
    assert set(live['memory_ids'])=={b.memory_id,s.memory_id}
    assert live['source_hash']==d['source_hash'] and saved_diary(db,U,DAY.isoformat())['needs_refresh']
    assert not svc.list_open_reviews(U)
    assert add(1,'午餐吃牛肉麵').status=='duplicate'
    assert add(4,'午餐吃拉麵').status=='conflict'
    assert add(5,'午餐吃炒飯').status=='conflict'  # fabricated evidence cannot overwrite
    assert rows(db)[b.memory_id]['status']=='current'
    with get_connection(db) as c:
        assert not c.execute('PRAGMA foreign_key_check').fetchall()
        assert c.execute("SELECT count(*) FROM revisions WHERE reason LIKE 'memory_auto_%'").fetchone()[0]==2
    print('PASS: automatic correction/update, rollback, versions, diary links, fingerprint, duplicate, fallback review; exactly one evaluator call per add')


def test_diary(db):
    seed(db)
    class AutoModel(FixedModel):
        def complete(self,system,user,**kw):
            result=super().complete(system,user,**kw)
            if system not in (CONFLICT_SYSTEM_PROMPT,EVALUATOR_SYSTEM_PROMPT):return result
            p=json.loads(user);out=json.loads(result)
            for item in out.get('comparisons',[]):
                if item['memory_id']==p.get('conflict_with') and item['relation']=='conflict':
                    item.update(relation='correction',source_index=0,quote=p['candidate']['content'])
            return json.dumps(out)
    model=AutoModel();repo=DiaryRepository(db);svc=DiaryService(repo,DiaryGenerator(model.complete),editor=DiaryEditor(model.complete),extractor=mock_extractor)
    original=svc.generate_diary(U,DAY.isoformat())
    edited=svc.edit_diary(U,original['diary_id'],EDITED)
    assert edited['revision']==2 and edited['content']==EDITED
    all_rows=rows(db)
    assert all_rows['M1']['status']==all_rows['M2']['status']=='corrected'
    assert sum(x['status']=='corrected' for x in edited['memory_changes'])==2
    assert not svc.memory_service.list_open_reviews(U)
    assert len(repo.history(U,original['diary_id']))==1
    assert {'午餐吃牛肉麵','沒有參加專題會議'} <= {all_rows[mid]['content'] for mid in edited['memory_ids']}
    with get_connection(db) as c:assert not c.execute('PRAGMA foreign_key_check').fetchall()
    print('PASS: automatic correction inside diary edit, source version and links')

if __name__=='__main__':
    with tempfile.TemporaryDirectory() as tmp, patch('backend.memory.pipeline.safe_embedding',return_value=([1.,0.],'mock-test')):
        test_chat(str(Path(tmp)/'chat.db'))
        test_diary(str(Path(tmp)/'diary.db'))
