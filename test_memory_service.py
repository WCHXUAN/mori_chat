"""Deterministic integration tests (no LLM/embedding service required)."""
import json
import tempfile
from datetime import date
from pathlib import Path
from backend.database import init_db,get_connection,db_list_memories,db_day_memories,db_fetch_memory_search_rows
from backend.memory.service import MemoryService
from backend.memory.repository import MemoryRepository
from backend.memory.models import SourceRef,MemoryValidationError
from backend.memory.prompts import EVALUATOR_SYSTEM_PROMPT, SOURCE_SYSTEM_PROMPT,CONFLICT_SYSTEM_PROMPT
from backend.memory.conflict_detector import ConflictDetector
from backend.memory.source_checker import SourceChecker
from backend.memory.fingerprint import memories_fingerprint
from backend.diary.repository import DiaryRepository
from backend.diary.models import GeneratedDiary
from backend.diary.service import saved_diary
from unittest.mock import patch

U='USER'; DAY=date(2026,12,4); T='2026-12-04T12:00:00+08:00'

def fields(value, relation='午餐', valid_from='2026-12-04'):
    return dict(content=value,kind='status') if relation=='飲品' else dict(content=value,kind='event',event_time={'start_date':valid_from})

def complete(system,user,**kwargs):
    p=json.loads(user)
    if system in (SOURCE_SYSTEM_PROMPT,EVALUATOR_SYSTEM_PROMPT):
        v=p['candidate']['content']; evidence=[{'source_index':i,'quote':v} for i,s in enumerate(p['sources']) if v in s['text']]
        source_result=dict(supported=bool(evidence),reason='固定引文驗證',evidence=evidence)
        if system==SOURCE_SYSTEM_PROMPT or not source_result['supported']:
            return json.dumps(source_result)
    assert system in (CONFLICT_SYSTEM_PROMPT,EVALUATOR_SYSTEM_PROMPT)
    c=p['candidate']; rows=[]
    for r in p['candidates']:
        if r['kind']!=c['kind']: rel='independent'
        elif r['content']==c['content'] and r['event_time']==c['event_time']: rel='duplicate'
        else: rel='conflict'
        rows.append(dict(memory_id=r['id'],relation=rel,reason='固定語意分類'))
    assert len(rows)<=5
    conflict_result=dict(comparisons=rows,question='請問哪個記憶正確？')
    if system==EVALUATOR_SYSTEM_PROMPT:
        conflict_result.update(source_result)
    return json.dumps(conflict_result)

def verify_components():
    rows=[]
    for i in range(8):
        rows.append(dict(fields(str(i)),id=f'M{i}',event_id=f'E{i}',vector_json=json.dumps([1.,float(i)]),dimension=2,embedding_model='mock-test'))
    seen=[]
    def check_rank(system,user,**kwargs):
        p=json.loads(user);seen.extend(r['id'] for r in p['candidates'])
        return json.dumps({'comparisons':[dict(memory_id=r['id'],relation='independent',reason='test') for r in p['candidates']]})
    detector=ConflictDetector(check_rank)
    detector.detect(fields('候選'),dict(vector_json='[1,0]',dimension=2,embedding_model='mock-test'),list(reversed(rows)))
    assert seen==['M0','M1','M2','M3','M4']
    assert memories_fingerprint(rows)==memories_fingerprint(list(reversed(rows)))
    assert memories_fingerprint(rows)==memories_fingerprint([dict(r,id='new'+r['id']) for r in rows])
    def false_quote(*args,**kwargs):
        return json.dumps({'supported':True,'reason':'test','evidence':[{'source_index':0,'quote':'不存在的引文'}]})
    try:SourceChecker(false_quote).check(fields('候選'),[{'text':'真實來源'}]);raise AssertionError('invented quote accepted')
    except MemoryValidationError:pass
    print('PASS: Top-5 ranking, canonical fingerprint, invalid quote')

def main():
    verify_components()
    with tempfile.TemporaryDirectory() as tmp, patch('backend.memory.pipeline.safe_embedding',return_value=([1.,0.],'mock-test')):
        db=str(Path(tmp)/'test.db');init_db(db)
        with get_connection(db) as c:
            c.execute('INSERT INTO users VALUES (?,?,?,?,?,1)',(U,'test@example.com','test','hash',T))
            c.execute('INSERT INTO users VALUES (?,?,?,?,?,1)',('OTHER','other@example.com','other','hash',T))
            c.execute('INSERT INTO conversations VALUES (?,?,?)',('S',U,T))
            for i,text in enumerate(['咖哩飯','牛肉麵','義大利麵','茶','咖啡','果汁','2026-12-05改喝果汁'],1):
                c.execute('INSERT INTO messages(id,user_id,session_id,role,text,sent_at) VALUES (?,?,?,?,?,?)',(str(i),U,'S','user',text,T))
        calls=[]
        def counted_complete(system,user,**kw):
            calls.append(system)
            return complete(system,user,**kw)
        repo=MemoryRepository(db); svc=MemoryService(repo,counted_complete); diary=DiaryRepository(db)
        def add(v,i,relation='午餐',valid_from='2026-12-04'):
            r=svc.add_memory(U,fields(v,relation,valid_from),[SourceRef('message',str(i))]); print(v,r.status,r.memory_id,r.review_id);return r
        def rows():
            with get_connection(db) as c:return {r['id']:dict(r) for r in c.execute('SELECT * FROM memories WHERE user_id=?',(U,))}
        assert add('不存在',1).status=='unsupported'
        a=add('咖哩飯',1);assert a.status=='added'
        assert add('咖哩飯',1).memory_id==a.memory_id and len(rows())==1
        d=diary.save(U,DAY,GeneratedDiary('日記','吃咖哩飯',[a.memory_id]),expected_revision=0)
        assert not saved_diary(db,U,DAY.isoformat())['needs_refresh']
        b=add('牛肉麵',2);assert b.status=='conflict' and rows()[b.memory_id]['status']=='pending'
        assert add('牛肉麵',2).review_id==b.review_id
        assert b.memory_id not in {m['id'] for m in db_list_memories(db,U)}
        assert b.memory_id not in {m['id'] for m in db_fetch_memory_search_rows(db,U)}
        assert b.memory_id not in {m['id'] for m in db_day_memories(db,U,DAY.isoformat())}
        assert not saved_diary(db,U,DAY.isoformat())['needs_refresh']
        # Selection: pending wins, corrected links move, stored hash stays unchanged.
        resolved=svc.resolve_by_selection(U,b.review_id,b.memory_id)
        assert resolved['status']=='resolved' and resolved['selected_memory_id']==b.memory_id
        assert rows()[a.memory_id]['status']=='corrected' and rows()[b.memory_id]['status']=='current'
        live=diary.get(U,DAY);assert live['memory_ids']==[b.memory_id] and live['source_hash']==d['source_hash']
        assert saved_diary(db,U,DAY.isoformat())['needs_refresh']
        assert json.loads(diary.history(U,d['diary_id'])[0]['memory_ids'])==[a.memory_id]
        print('選擇解決：',resolved['selected_memory_id'],'日記 hash 已過時')
        # New resolution: correct the pending record, preserve old state as historical.
        tea=add('茶',4,'飲品'); assert tea.status=='added'
        coffee=add('咖啡',5,'飲品');assert coffee.status=='conflict'
        try:
            svc.resolve_with_new(U,coffee.review_id,fields('不存在','飲品','2026-12-05'),[SourceRef('message','7')],decisions={tea.memory_id:'updated',coffee.memory_id:'corrected'})
            raise AssertionError('Unsupported resolution accepted')
        except MemoryValidationError:pass
        assert svc.get_review(U,coffee.review_id)['status']=='open'
        before_calls=len(calls)
        res=svc.resolve_with_new(U,coffee.review_id,fields('果汁','飲品','2026-12-05'),[SourceRef('message','7')],decisions={tea.memory_id:'updated',coffee.memory_id:'corrected'})
        assert calls[before_calls:]==[EVALUATOR_SYSTEM_PROMPT]
        assert rows()[tea.memory_id]['status']=='historical'
        assert rows()[coffee.memory_id]['status']=='corrected'
        assert rows()[res['selected_memory_id']]['status']=='current'
        assert rows()[res['selected_memory_id']]['logical_id']==rows()[tea.memory_id]['logical_id']
        print('新增解決：',res['selected_memory_id'],res['decisions'])
        # Ownership and repeated resolution.
        try:svc.get_review('OTHER',b.review_id);raise AssertionError('cross-user access')
        except MemoryValidationError:pass
        try:svc.resolve_by_selection(U,b.review_id,b.memory_id);raise AssertionError('repeated resolution')
        except MemoryValidationError:pass
        # Overlap: one current memory belongs to multiple open conflicts.
        x=add('咖哩飯',1); y=add('義大利麵',3)
        assert x.status==y.status=='conflict'
        assert b.memory_id in {m['id'] for m in svc.get_review(U,x.review_id)['memories']}
        assert b.memory_id in {m['id'] for m in svc.get_review(U,y.review_id)['memories']}
        svc.resolve_by_selection(U,x.review_id,x.memory_id)
        assert svc.get_review(U,y.review_id)['stale']
        try:svc.resolve_by_selection(U,y.review_id,y.memory_id);raise AssertionError('stale review accepted')
        except MemoryValidationError:pass
        refreshed=svc.recheck_review(U,y.review_id)
        assert not refreshed['stale'] and x.memory_id in {m['id'] for m in refreshed['memories']}
        svc.resolve_by_selection(U,y.review_id,y.memory_id)
        assert rows()[x.memory_id]['status']=='corrected'
        with get_connection(db) as c:assert not c.execute('PRAGMA foreign_key_check').fetchall()
        print('PASS: memory service')

if __name__=='__main__':main()
