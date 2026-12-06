from .models import MemoryValidationError
from .prompts import CONFLICT_SYSTEM_PROMPT
from .source_checker import model_json
from .retrieval import rank_vectors
from .fingerprint import canonical

class ConflictDetector:
    def __init__(self, complete): self.complete=complete

    def detect(self, candidate, search, current):
        top=rank_vectors(search,current,top_k=5,strict=True)
        if not top: return [], [], ''
        obj=model_json(self.complete,CONFLICT_SYSTEM_PROMPT,{'candidate':canonical(candidate),'candidates':[dict(canonical(r),id=r['id']) for r in top]})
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
