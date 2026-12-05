"""Public entry point for cross-module memory writes."""
from datetime import datetime
from .models import SourceRef, AddMemoryResult, MemoryValidationError
from .repository import MemoryRepository, new_id, now
from .source_checker import SourceChecker
from .conflict_detector import ConflictDetector
from .conflict_resolver import ConflictResolver
from .pipeline import make_search_record

class MemoryService:
    def __init__(self, repository, complete, *, embed=make_search_record):
        self.repository=repository
        self.checker=SourceChecker(complete)
        self.detector=ConflictDetector(complete)
        self.resolver=ConflictResolver(repository)
        self.embed=embed

    @staticmethod
    def _candidate(fields):
        required={'topic_id','subject_id','relation','value'}
        optional={'event_id','modality','temporal_scope','valid_from'}
        if not isinstance(fields,dict) or not required<=fields.keys() or set(fields)-required-optional:
            raise MemoryValidationError('候選記憶欄位不正確。')
        if any(not isinstance(v,str) or not v.strip() for k,v in fields.items() if k!='valid_from' or v is not None):
            raise MemoryValidationError('候選記憶文字欄位不得為空。')
        if fields.get('valid_from'):
            try: datetime.fromisoformat(fields['valid_from'])
            except ValueError as exc: raise MemoryValidationError('valid_from 格式不正確。') from exc
        return dict({'event_id':new_id('EVT_'),'modality':'已確定','temporal_scope':'未知','valid_from':None},**fields,id=new_id('MEM_'),logical_id=new_id('LOG_'),recorded_at=now(),valid_to=None,status='current')

    def add_memory(self,user_id,fields,sources):
        m=self._candidate(fields); refs=tuple(sources)
        raw,current=self.repository.snapshot(user_id,refs)
        supported,reason,evidence=self.checker.check(m,raw)
        if not supported: return AddMemoryResult('unsupported',reason=reason)
        search=self.embed(m)
        duplicates,conflicts,question=self.detector.detect(m,search,current)
        return self.repository.commit_add(user_id,refs,raw,current,m,search,evidence,duplicates,conflicts,question)

    def list_open_reviews(self,user_id): return self.repository.list_reviews(user_id)
    def get_review(self,user_id,review_id): return self.repository.get_review(user_id,review_id)

    def recheck_review(self,user_id,review_id,*,candidate_memory_id=None):
        """Refresh overlapping reviews after another resolution invalidates a member."""
        review,candidate,search,current=self.repository.review_snapshot(user_id,review_id,candidate_memory_id)
        duplicates,conflicts,question=self.detector.detect(candidate,search,[r for r in current if r['id']!=candidate['id']])
        return self.repository.refresh_review(user_id,review,candidate,search,current,duplicates,conflicts,question)

    def resolve_by_selection(self,user_id,review_id,memory_id):
        return self.resolver.select(user_id,review_id,memory_id)

    def resolve_with_new(self,user_id,review_id,fields,sources,*,decisions):
        review=self.repository.get_review(user_id,review_id)
        if review['status']!='open' or review['stale']: raise MemoryValidationError('衝突已失效。')
        members={m['id']:m for m in review['memories']}
        if set(decisions)!=set(members) or any(v not in ('corrected','updated') for v in decisions.values()):
            raise MemoryValidationError('必須為每筆衝突成員指定 corrected 或 updated。')
        m=self._candidate(fields); refs=tuple(sources)
        raw,current=self.repository.snapshot(user_id,refs)
        supported,reason,evidence=self.checker.check(m,raw)
        if not supported: raise MemoryValidationError('新記憶未獲來源支持：'+reason)
        search=self.embed(m)
        duplicate,conflict,_=self.detector.detect(m,search,[r for r in current if r['id'] not in members])
        if duplicate or conflict: raise MemoryValidationError('新記憶與衝突範圍外的記憶重複或衝突，請先處理。')
        return self.repository.commit_resolution(user_id,review,m['id'],decisions,new=m,search=search,evidence=evidence,refs=refs,sources=raw,current=current)
