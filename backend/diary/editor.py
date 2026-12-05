import json, difflib, uuid
from datetime import date, datetime, timezone
from .generator import parse_json
from .models import DiaryError
from .prompts import EDIT_SYSTEM_PROMPT
from ..memory.pipeline import make_search_record

class DiaryEditor:
    def __init__(self, complete): self.complete=complete
    def analyze(self, diary, linked, related, content):
        old=diary['content']; by_id={m['id']:m for m in related+linked}; linked_ids={m['id'] for m in linked}
        if not content.strip(): return [{'action':'unlink','memory_id':mid,'reason':'清空日記'} for mid in sorted(linked_ids)]
        diff=[{'old':old[a:b],'new':content[c:d]} for tag,a,b,c,d in difflib.SequenceMatcher(None,old,content,autojunk=False).get_opcodes() if tag!='equal']
        raw=self.complete(EDIT_SYSTEM_PROMPT,json.dumps({'date':diary['entry_date'],'old_content':old,'new_content':content,'changes':diff,'linked_memories':linked,'related_memories':related},ensure_ascii=False),max_output_tokens=3000)
        if raw is None: raise DiaryError('Mock 模式不支援語意編輯。',503)
        ops=parse_json(raw).get('operations'); seen=set(); out=[]
        if not isinstance(ops,list): raise DiaryError('無效操作計畫。')
        for op in ops:
            if not isinstance(op,dict): raise DiaryError('無效操作。')
            action=op.get('action'); mid=op.get('memory_id'); reason=op.get('reason')
            if action not in ('add','update','delete','link','unlink') or not isinstance(reason,str) or not reason.strip(): raise DiaryError('無效操作。')
            item={'action':action,'reason':reason}
            if action!='add':
                if not isinstance(mid,str) or mid not in by_id or mid in seen: raise DiaryError('無效或重複記憶 ID。')
                seen.add(mid); item['memory_id']=mid
                if action in ('update','delete','unlink') and mid not in linked_ids: raise DiaryError('不可修改未關聯記憶。')
                if action in ('update','delete') and by_id[mid]['status']!='current': raise DiaryError('只能修正 current 記憶。')
                if action=='link' and by_id[mid]['status']=='corrected': raise DiaryError('不可關聯失效記憶。')
            if action in ('add','update'):
                fields=op.get('memory' if action=='add' else 'changes'); allowed={'subject_id','relation','value','modality'}
                if action=='add': allowed|={'topic_id','temporal_scope','valid_from'}
                if not isinstance(fields,dict) or not fields or set(fields)-allowed or any(not isinstance(v,str) or not v.strip() for v in fields.values()): raise DiaryError('無效記憶欄位。')
                if action=='add':
                    if set(fields)!=allowed: raise DiaryError('新增記憶欄位不足。')
                    try: date.fromisoformat(fields['valid_from'])
                    except ValueError as exc: raise DiaryError('無效記憶日期。') from exc
                    m=dict(fields,logical_id='LOG_'+uuid.uuid4().hex,event_id='EVT_'+uuid.uuid4().hex,version=1,valid_to=None)
                else:
                    m={**by_id[mid],**fields,'version':by_id[mid]['version']+1}
                m.update(id='MEM_'+uuid.uuid4().hex,status='current',recorded_at=datetime.now(timezone.utc).isoformat())
                item.update(memory=m,search=make_search_record(m))
            out.append(item)
        return out
