from datetime import date, datetime
from ..temporal import TAIPEI, local_instant
from ..database import db_get_memories_by_ids, db_user_message_times, get_connection
from ..memory.pipeline import run_extraction_batch
from ..memory.retrieval import hybrid_search
from .models import DiaryContext, DiaryError, GeneratedDiary
from .repository import DiaryRepository
from .generator import DiaryGenerator
from .editor import DiaryEditor

def parse_day(value):
    day=date.fromisoformat(value) if value else datetime.now(TAIPEI).date()
    if day>datetime.now(TAIPEI).date():raise ValueError('不能生成未來日記。')
    return day

class DiaryService:
    def __init__(self,repository,generator,*,editor=None,extractor=None):
        self.repository=repository; self.generator=generator; self.editor=editor; self.extractor=extractor
    def related(self,u,day,query,exclude):
        if not query.strip():return []
        hits=hybrid_search(self.repository.db_path,query[:1000],mode='at_date',query_date=day.isoformat(),user_id=u,top_k=10,allow_mock=False)
        return db_get_memories_by_ids(self.repository.db_path,u,[h['id'] for h in hits if h['id'] not in exclude and h.get('eligible') and h.get('status')!='corrected'])
    def generate_diary(self,u,day_str=None,*,retry=False):
        day=parse_day(day_str); repo=self.repository; old=repo.get(u,day)
        if old and old['generator']=='manual':return dict(old,state='manual')
        messages=repo.get_day_messages(u,day)
        if messages:
            summary=run_extraction_batch(repo.db_path,u,extractor=self.extractor,message_ids=[m['id'] for m in messages],retry=retry)
            if summary.get('error'):raise DiaryError('記憶擷取尚未完成。',503)
        memories=repo.get_day_memories(u,day); fp=repo.fingerprint(u,day)
        if old and not old['needs_refresh'] and old['source_hash']==fp and all(m['status']!='corrected' for m in repo.get_linked_memories(u,old['diary_id'])):return dict(old,state='cached')
        try:background=self.related(u,day,' '.join(m['text'] for m in messages),{m['id'] for m in memories})
        except Exception:background=[]
        result=self.generator.generate(DiaryContext(day,memories,background,messages))
        if not result.content:return dict(old or {},state='empty')
        return dict(repo.save(u,day,result,expected_revision=old['revision'] if old else 0,source_hash=fp),state='generated')
    def edit_diary(self,user_id,diary_id,new_content,*,expected_revision=None):
        if not isinstance(new_content,str):raise ValueError('日記內容必須為文字。')
        repo=self.repository; old=repo.get_by_id(user_id,diary_id)
        if not old:raise DiaryError('找不到日記。',404)
        if expected_revision is not None and old['revision']!=expected_revision:raise DiaryError('日記已更新，請重新載入。',409)
        if old['content']==new_content:return dict(old,state='unchanged',memory_changes=[])
        linked=repo.get_linked_memories(user_id,diary_id)
        related=self.related(user_id,date.fromisoformat(old['entry_date']),new_content,{m['id'] for m in linked})
        ops=self.editor.analyze(old,linked,related,new_content)
        return repo.apply_edit(user_id,old,linked,related,new_content,ops)

def saved_diary(db_path,user_id,day_str,**kwargs):
    repo=DiaryRepository(db_path); day=parse_day(day_str); d=repo.get(user_id,day)
    if not d:return {'status':'ok','entry_date':day.isoformat(),'title':'我的日記','content':'','revision':0,'memory_ids':[],'memories':[],'history':[],'needs_generation':bool(repo.get_day_messages(user_id,day) or repo.get_day_memories(user_id,day)),'generation_key':repo.fingerprint(user_id,day)}
    linked=repo.get_linked_memories(user_id,d['diary_id']); stale=bool(d['needs_refresh'] or any(m['status']=='corrected' for m in linked) or (d['generator']!='manual' and d['source_hash']!=repo.fingerprint(user_id,day)))
    return dict(d,status='ok',memories=linked,history=repo.history(user_id,d['diary_id']),needs_generation=stale and d['generator']!='manual',needs_refresh=stale,generation_key=repo.fingerprint(user_id,day))

def list_dates(db_path,user_id,month=None):
    counts={}
    for t in db_user_message_times(db_path,user_id):
        k=local_instant(t).date().isoformat(); counts[k]=counts.get(k,0)+1
    with get_connection(db_path) as c:entries={r['entry_date']:dict(r) for r in c.execute('SELECT * FROM diaries WHERE user_id=?',(user_id,))}
    return [{'date':k,'has_diary':k in entries,'user_messages':counts.get(k,0),'title':entries.get(k,{}).get('title')} for k in sorted(counts.keys()|entries.keys(),reverse=True) if not month or k.startswith(month)]

def read_diary(db_path,user_id,day_str=None,*,complete,extractor=None,retry=False,**kwargs):
    return DiaryService(DiaryRepository(db_path),DiaryGenerator(complete),extractor=extractor).generate_diary(user_id,day_str,retry=retry)

def edit_diary(db_path,user_id,diary_id,content,revision,*,complete):
    return DiaryService(DiaryRepository(db_path),DiaryGenerator(complete),editor=DiaryEditor(complete)).edit_diary(user_id,diary_id,content,expected_revision=revision)
