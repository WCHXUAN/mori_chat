from .models import MemoryValidationError
from .prompts import CONFLICT_SYSTEM_PROMPT
from .source_checker import model_json
from .retrieval import rank_vectors
from .fingerprint import canonical

class ConflictDetector:
    def __init__(self, complete): self.complete=complete

    @staticmethod
    def shortlist(search, current, conflict_with=None):
        top=rank_vectors(search,current,top_k=5,strict=True)
        # An explicitly named diary predecessor must be examined even outside Top-5.
        if conflict_with and conflict_with not in {r['id'] for r in top}:
            target=next((r for r in current if r['id']==conflict_with),None)
            if target is not None: top=[*top[:4],target]
        return top

    @staticmethod
    def payload(candidate, top, sources, conflict_with, before_content):
        return {'candidate':canonical(candidate),'candidates':[dict(canonical(r),id=r['id']) for r in top],
                'sources':list(sources),'conflict_with':conflict_with,'before_content':before_content}

    def classify(self, candidate, search, current, *, sources=(), conflict_with=None, before_content=None):
        top=self.shortlist(search,current,conflict_with)
        if not top: return [], [], {}, ''
        obj=model_json(self.complete,CONFLICT_SYSTEM_PROMPT,self.payload(candidate,top,sources,conflict_with,before_content))
        return self.validate(obj,candidate,top,sources)

    @staticmethod
    def validate(obj,candidate,top,sources):
        rows={r['id']:r for r in top}
        comparisons=obj.get('comparisons'); seen=set(); duplicates=[]; conflicts=[]; replacements={}
        if not isinstance(comparisons,list): raise MemoryValidationError('衝突判斷格式錯誤。')
        for item in comparisons:
            if not isinstance(item,dict): raise MemoryValidationError('衝突判斷格式錯誤。')
            mid,rel=item.get('memory_id'),item.get('relation')
            if not isinstance(mid,str) or mid not in rows or mid in seen or rel not in ('duplicate','conflict','independent','correction','update') or not isinstance(item.get('reason'),str):
                raise MemoryValidationError('衝突判斷包含無效或重複 ID。')
            seen.add(mid)
            if rel=='duplicate': duplicates.append(mid)
            elif rel=='conflict': conflicts.append(mid)
            elif rel in ('correction','update'):
                i,q=item.get('source_index'),item.get('quote')
                valid=type(i) is int and 0<=i<len(sources) and isinstance(q,str) and bool(q.strip()) and q in sources[i]['text']
                if valid and rel=='update':
                    valid=candidate['kind']==rows[mid]['kind']=='status' and sources[i]['kind']=='message'
                if valid and canonical(candidate)!=canonical(rows[mid]):
                    replacements[mid]={'decision':'corrected' if rel=='correction' else 'updated','reason':item['reason'],'source_index':i,'quote':q}
                else: conflicts.append(mid)
        if seen!=set(rows): raise MemoryValidationError('模型未判斷全部候選記憶。')
        # Conservative policy: only one unambiguous predecessor, no mixed decisions.
        if replacements and (duplicates or conflicts or len(replacements)!=1):
            conflicts.extend(replacements); replacements={}
        question=obj.get('question','')
        if conflicts and (not isinstance(question,str) or not question.strip()): question='這些記憶描述的事實是否需要更正，還是情況已經改變？'
        return duplicates,conflicts,replacements,question

    def detect(self,candidate,search,current):
        # Legacy review/recheck paths must not silently auto-resolve.
        duplicates,conflicts,_,question=self.classify(candidate,search,current)
        return duplicates,conflicts,question
