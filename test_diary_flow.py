"""Fixed-data two-stage generation and atomic diary edit integration tests."""
import json
import tempfile
from datetime import date
from pathlib import Path
from unittest.mock import patch
from backend.database import init_db, get_connection, db_store_memory, db_pending_user_messages, VersionConflict
from backend.diary import DiaryRepository, DiaryGenerator, DiaryEditor, DiaryService, DiaryContext, DiaryError
from backend.diary.prompts import SYSTEM_PROMPT, SOURCE_MATCH_SYSTEM_PROMPT, EDIT_SYSTEM_PROMPT
from backend.diary.service import saved_diary
from backend.memory.pipeline import make_search_record, mock_extractor, run_extraction_batch
from backend.memory.prompts import EVALUATOR_SYSTEM_PROMPT, SOURCE_SYSTEM_PROMPT, CONFLICT_SYSTEM_PROMPT
from backend.memory.service import MemoryService
from backend.memory.repository import MemoryRepository
from backend.memory.models import SourceRef

U = 'U'
DAY = date(2026, 12, 4)
T = '2026-12-04T12:00:00+08:00'
ORIGINAL = '午餐吃咖哩飯。參加專題會議。搭公車回家。'
EDITED = '午餐吃牛肉麵。沒有參加專題會議。完成重構。修好登入功能。買了新鍵盤。'
ROWS = [('M1','午餐','午餐吃咖哩飯'),('M2','參與會議','參加專題會議'),
        ('M3','交通方式','搭公車回家'),('M4','購物','買了新鍵盤'),
        ('M5','晚餐','晚餐吃咖哩飯')]
MESSAGES = [('C1','午餐吃咖哩飯。'),('C2','參加專題會議。'),
            ('C3','搭公車回家。'),('C4','晚餐吃咖哩飯。')]


def fields(relation, value):
    return dict(content=value,kind='event',event_time={'start_date':DAY.isoformat()})


def seed(db):
    init_db(db)
    with get_connection(db) as c:
        c.execute('INSERT INTO users VALUES (?,?,?,?,?,1)',(U,'test@example.com','test','hash',T))
        c.execute('INSERT INTO conversations VALUES (?,?,?)',('S',U,T))
        for mid, text in MESSAGES:
            c.execute('INSERT INTO messages(id,user_id,session_id,role,text,sent_at) VALUES (?,?,?,?,?,?)',(mid,U,'S','user',text,T))
        c.execute('INSERT INTO messages(id,user_id,session_id,role,text,sent_at) VALUES (?,?,?,?,?,?)',('ASSISTANT',U,'S','assistant','請試試喝咖啡。',T))
    for mid, relation, value in ROWS:
        m=dict(fields(relation,value),id=mid,logical_id='L'+mid,event_id='E'+mid,recorded_at=T)
        db_store_memory(db,U,m,make_search_record(m))


class FixedModel:
    def __init__(self):
        self.calls=[]
        self.bad_source=False
        self.style_only=False

    def complete(self, system, user, **kwargs):
        p=json.loads(user); self.calls.append(system)
        if system==SYSTEM_PROMPT:
            assert all('ref' not in m and 'id' not in m for m in p['daily_memories'])
            # Even if writer returns bogus associations, stage two is authoritative.
            return json.dumps(dict(title='日記',content=ORIGINAL,memory_refs=['M5','invented']),ensure_ascii=False)
        if system==SOURCE_MATCH_SYSTEM_PROMPT:
            matches=[]
            for source in p['sources']:
                text=source['text'].rstrip('。')
                if text.startswith('晚餐'):
                    continue
                if text=='參加專題會議' and '沒有參加專題會議' in p['content']:
                    continue
                if text in p['content']:
                    matches.append(dict(ref=source['ref'],diary_quote=text,source_quote=text))
            if self.bad_source:
                matches.append(dict(ref='nonexistent',diary_quote='不存在',source_quote='不存在'))
            return json.dumps(dict(matches=matches),ensure_ascii=False)
        if system==EDIT_SYSTEM_PROMPT:
            if self.style_only:
                return '{"operations":[]}'
            return json.dumps({'operations':[
                dict(action='update',memory_id='M1',reason='修正午餐',changes={'content':'午餐吃牛肉麵'}),
                dict(action='delete',memory_id='M2',reason='明確否定會議',changes={'content':'沒有參加專題會議'}),
                dict(action='unlink',memory_id='M3',reason='省略'),
                dict(action='add',reason='新增事件',memory=fields('工作','完成重構')),
                dict(action='add',reason='新增事件',memory=fields('登入','修好登入功能')),
                # Repeated addition must be recognized against the first planned addition.
                dict(action='add',reason='重複候選',memory=fields('工作','完成重構')),
                dict(action='add',reason='已有記憶',memory=fields('購物','買了新鍵盤')),
                dict(action='add',reason='不受支持',memory=fields('論文','完成論文')),
            ]},ensure_ascii=False)
        if system in (SOURCE_SYSTEM_PROMPT,EVALUATOR_SYSTEM_PROMPT):
            v=p['candidate']['content']
            evidence=[dict(source_index=i,quote=v) for i,s in enumerate(p['sources']) if v in s['text']]
            source_result=dict(supported=bool(evidence),reason='來源核對' if evidence else '來源不支持',evidence=evidence)
            if system==SOURCE_SYSTEM_PROMPT or not source_result['supported']:
                return json.dumps(source_result)
        if system in (CONFLICT_SYSTEM_PROMPT,EVALUATOR_SYSTEM_PROMPT):
            candidate=p['candidate']; comparisons=[]
            for m in p['candidates']:
                rel='independent'
                if category(m['content'])==category(candidate['content']):
                    rel='duplicate' if m['content']==candidate['content'] else 'conflict'
                comparisons.append(dict(memory_id=m['id'],relation=rel,reason='固定分類'))
            conflict_result=dict(comparisons=comparisons,question='哪筆記憶正確？')
            if system==EVALUATOR_SYSTEM_PROMPT:
                conflict_result.update(source_result)
            return json.dumps(conflict_result)
        raise AssertionError('Unexpected model prompt')


def rows(db):
    with get_connection(db) as c:
        return {r['id']:dict(r) for r in c.execute('SELECT * FROM memories WHERE user_id=?',(U,))}


def test_flow(db):
    seed(db)
    model=FixedModel(); repo=DiaryRepository(db); generator=DiaryGenerator(model.complete)
    svc=DiaryService(repo,generator,editor=DiaryEditor(model.complete),extractor=mock_extractor)
    # Invalid second-stage result must not save an entry.
    model.bad_source=True
    try:
        svc.generate_diary(U,DAY.isoformat()); raise AssertionError('Invalid source accepted')
    except DiaryError:
        pass
    assert repo.get(U,DAY) is None
    model.bad_source=False; model.calls.clear()
    original=svc.generate_diary(U,DAY.isoformat())
    assert model.calls==[SYSTEM_PROMPT,SOURCE_MATCH_SYSTEM_PROMPT]
    assert original['content']==ORIGINAL
    assert original['memory_ids']==['M1','M2','M3']
    assert original['message_ids']==['C1','C2','C3']
    print('生成：',original['content'])
    print('記憶：',original['memory_ids'],'聊天：',original['message_ids'])
    assert [m['id'] for m in saved_diary(db,U,DAY.isoformat())['messages']]==['C1','C2','C3']
    assert svc.generate_diary(U,DAY.isoformat())['state']=='cached'
    assert len(model.calls)==2

    # A corrupt source result aborts the complete edit before any write.
    model.bad_source=True
    before=rows(db)
    try:
        svc.edit_diary(U,original['diary_id'],EDITED); raise AssertionError('Invalid source accepted')
    except DiaryError:
        pass
    assert repo.get(U,DAY)=={k:v for k,v in original.items() if k!='state'} and rows(db)==before
    model.bad_source=False
    # An exception during the repository transaction must roll back both manual
    # diary text and the newly staged review/memory writes.
    with patch.object(repo,'_links',side_effect=VersionConflict('test rollback')):
        try:
            svc.edit_diary(U,original['diary_id'],EDITED); raise AssertionError('Expected rollback')
        except VersionConflict:
            pass
    assert rows(db)==before and repo.get(U,DAY)['revision']==1 and not repo.history(U,original['diary_id'])
    assert not svc.memory_service.list_open_reviews(U)
    edited=svc.edit_diary(U,original['diary_id'],EDITED,expected_revision=1)
    print('編輯：',edited['content'])
    print('變更：',json.dumps(edited['memory_changes'],ensure_ascii=False,indent=2))
    assert edited['content']==EDITED and edited['revision']==2 and edited['generator']=='manual'
    assert edited['message_ids']==[]
    all_rows=rows(db); linked={all_rows[mid]['content'] for mid in edited['memory_ids']}
    assert linked=={'完成重構','修好登入功能','買了新鍵盤'}
    assert all_rows['M1']['status']==all_rows['M2']['status']==all_rows['M3']['status']=='current'
    pending=[m for m in all_rows.values() if m['status']=='pending']
    assert {m['content'] for m in pending}=={'午餐吃牛肉麵','沒有參加專題會議'}
    assert len(svc.memory_service.list_open_reviews(U))==2
    assert len(all_rows)==9
    assert '完成論文' not in {m['content'] for m in all_rows.values()}
    changes=edited['memory_changes']
    assert sum(c['status']=='added' for c in changes)==2
    assert sum(c['status']=='duplicate' for c in changes)==2
    assert sum(c['status']=='conflict' for c in changes)==2
    assert sum(c['status']=='unsupported' for c in changes)==1
    history=repo.history(U,original['diary_id']); assert len(history)==1
    assert json.loads(history[0]['memory_ids'])==['M1','M2','M3']
    assert json.loads(history[0]['message_ids'])==['C1','C2','C3']
    with get_connection(db) as c:
        assert not c.execute('PRAGMA foreign_key_check').fetchall()
        refs={r[0] for r in c.execute('SELECT memory_id FROM memory_diary_sources WHERE user_id=? AND diary_revision=2',(U,))}
        assert refs==set(edited['memory_ids'])|{m['id'] for m in pending}
    assert svc.edit_diary(U,original['diary_id'],EDITED)['state']=='unchanged'
    assert svc.generate_diary(U,DAY.isoformat())['state']=='manual'
    print('PASS: two stages, memory/message links, atomic edit, review, duplicate, unsupported, history, rollback')


def test_extraction(db):
    init_db(db)
    with get_connection(db) as c:
        c.execute('INSERT INTO users VALUES (?,?,?,?,?,1)',(U,'test@example.com','test','hash',T))
        c.execute('INSERT INTO conversations VALUES (?,?,?)',('S',U,T))
        c.execute('INSERT INTO messages(id,user_id,session_id,role,text,sent_at) VALUES (?,?,?,?,?,?)',('C1',U,'S','user','今天完成資料庫重構。',T))
    model=FixedModel(); mem=MemoryService(MemoryRepository(db),model.complete)
    def extract(_text):
        return {'facts':[dict(content='完成資料庫重構',kind='event',event_time={'start_date':DAY.isoformat()},
                              source_quote='今天完成資料庫重構。',source_message_id='C1')]}
    result=run_extraction_batch(db,U,extractor=extract,memory_service=mem)
    assert result['stored']==1 and result['processed']==1 and not result['error'],result
    assert EVALUATOR_SYSTEM_PROMPT in model.calls and not db_pending_user_messages(db,U)
    result=run_extraction_batch(db,U,extractor=extract,memory_service=mem)
    assert result['stored']==0 and len(rows(db))==1
    print('PASS: extraction uses new memory API; processed messages not extracted again')


def category(text):
    for word in ('午餐','晚餐','專題會議','公車','鍵盤','重構','登入','論文'):
        if word in text:return word
    return 'other'

def test_embedding(text, **kwargs):
    categories=['午餐','晚餐','專題會議','公車','鍵盤','重構','登入','論文','other']
    vector=[0.0]*len(categories)
    vector[categories.index(category(text))]=1.0
    return vector,'mock-test'

def main():
    with tempfile.TemporaryDirectory() as tmp, patch('backend.memory.pipeline.safe_embedding',side_effect=test_embedding), patch('backend.diary.service.hybrid_search',return_value=[]):
        test_flow(str(Path(tmp)/'diary.db'))
        test_extraction(str(Path(tmp)/'extraction.db'))


if __name__=='__main__':
    main()
