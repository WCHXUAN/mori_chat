import json
import math
from .models import MemoryValidationError
from .prompts import CONFLICT_SYSTEM_PROMPT
from .source_checker import model_json
from .fingerprint import canonical
from .retrieval import rank_vectors

def vector(record):
    try:
        v=json.loads(record['vector_json'])
        if not isinstance(v,list) or not v or len(v)!=record['dimension'] or any(type(x) not in (int,float) or not math.isfinite(x) for x in v) or not any(v):
            raise ValueError()
        return v
    except (TypeError, ValueError, KeyError) as exc:
        raise MemoryValidationError('記憶向量無效，請先重建 embedding。') from exc

class ConflictDetector:
    def __init__(self, complete):
        self.complete=complete

    def detect(self, candidate, search, current):
        top = rank_vectors(
            query_record=search,
            rows=current,
            top_k=5,
            min_similarity=None,
            strict=True,
        )
        if not top:
            return [], [], ''
        obj=model_json(self.complete,CONFLICT_SYSTEM_PROMPT,{'candidate':dict(canonical(candidate),event_id=candidate.get('event_id')),'candidates':[dict(canonical(r),id=r['id'],event_id=r['event_id']) for r in top]})
        comparisons=obj.get('comparisons'); expected={r['id'] for r in top}; seen=set(); duplicates=[]; conflicts=[]
        if not isinstance(comparisons,list): raise MemoryValidationError('衝突判斷格式錯誤。')
        for item in comparisons:
            if not isinstance(item,dict): raise MemoryValidationError('衝突判斷格式錯誤。')
            mid,rel=item.get('memory_id'),item.get('relation')
            if not isinstance(mid,str) or mid not in expected or mid in seen or rel not in ('duplicate','conflict','independent') or not isinstance(item.get('reason'),str):
                raise MemoryValidationError('衝突判斷包含無效或重複 ID。')
            seen.add(mid)
            if rel=='duplicate': duplicates.append(mid)
            if rel=='conflict': conflicts.append(mid)
        if seen!=expected: raise MemoryValidationError('模型未判斷全部 Top-5 記憶。')
        question=obj.get('question','')
        if conflicts and (not isinstance(question,str) or not question.strip()): raise MemoryValidationError('衝突缺少澄清問題。')
        return duplicates,conflicts,question
