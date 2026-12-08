"""Public entry point for cross-module memory writes."""
from .models import SourceRef, AddMemoryResult, MemoryValidationError, PreparedMemoryAdd
from .repository import MemoryRepository, new_id, now
from .evaluator import MemoryEvaluator
from .conflict_detector import ConflictDetector
from .conflict_resolver import ConflictResolver
from .pipeline import make_search_record

class MemoryService:
    def __init__(self, repository, complete, *, embed=make_search_record):
        self.repository=repository
        self.evaluator=MemoryEvaluator(complete)
        self.detector=ConflictDetector(complete)
        self.resolver=ConflictResolver(repository)
        self.embed=embed

    @staticmethod
    def _candidate(fields):
        from .event_time import validate_fields
        return dict(validate_fields(fields),id=new_id('MEM_'),logical_id=new_id('LOG_'),recorded_at=now(),status='current')

    def _prepare_add(self, fields, refs, raw, current, *, conflict_with=None, before_content=None, context=(), primary_source_id=None):
        m=self._candidate(fields)
        if not raw: raise MemoryValidationError('至少需要一個來源。')
        search=self.embed(m)
        supported,reason,evidence,duplicates,conflicts,replacements,question=self.evaluator.evaluate(
            m,search,current,raw,conflict_with=conflict_with,before_content=before_content,context=context,primary_source_id=primary_source_id)
        if not supported:
            return PreparedMemoryAdd(m,refs,raw,current,None,[],[],[],rejection=reason)
        if conflict_with is not None and conflict_with not in conflicts and conflict_with not in replacements:
            # An explicit diary correction must not silently become an independent
            # current memory if the intended predecessor was missed by Top-5/LLM.
            return PreparedMemoryAdd(m,refs,raw,current,None,[],[],[],
                                     rejection='未確認與指定舊記憶的衝突，未寫入記憶。')
        if replacements:
            old=next(r for r in current if r['id'] in replacements)
            m.update(logical_id=old['logical_id'],version=old.get('latest_version',old['version'])+1)
        return PreparedMemoryAdd(m,refs,raw,current,search,evidence,duplicates,conflicts,question,replacements=replacements)

    def add_memory(self,user_id,fields,sources,*,context_message_ids=(),primary_source_id=None):
        refs=tuple(sources)
        context_ids=tuple(dict.fromkeys(context_message_ids))
        from .context import CONTEXT_MESSAGES
        if len(context_ids)>CONTEXT_MESSAGES:
            raise MemoryValidationError('對話上下文超過上限。')
        if context_ids and primary_source_id is None:
            raise MemoryValidationError('對話上下文需要主要來源。')
        if context_ids:
            raw,current,context=self.repository.dialogue_snapshot(user_id,refs,context_ids)
        else:
            raw,current=self.repository.snapshot(user_id,refs)
            context=[]
        plan=self._prepare_add(fields,refs,raw,current,context=context,primary_source_id=primary_source_id)
        if plan.rejection is not None:
            return AddMemoryResult('unsupported',reason=plan.rejection)
        return self.repository.commit_add(user_id,refs,raw,current,plan.candidate,plan.search,
                                          plan.evidence,plan.duplicates,plan.conflicts,plan.question,plan.replacements,context_ids=context_ids,context=context)

    def delete_memory(self, user_id, memory_id):
        return self.repository.delete_memory(user_id, memory_id)

    def prepare_diary_additions(self,user_id,diary_id,revision,day,content,entries,*,timezone_name="Asia/Taipei",before_content=None):
        """Plan writes against the proposed manual diary version, outside a write transaction.

        Each entry has fields and optionally conflict_with. The future source is
        accepted only if the exact version/text exists when commit_prepared runs.
        Return plans and a simulated current set for the source matcher.
        """
        refs=(SourceRef('diary',diary_id,revision),)
        raw=[dict(kind='diary',id=diary_id,revision=revision,text=content,date=day,timezone=timezone_name)]
        _,current=self.repository.snapshot(user_id,())
        plans=[]
        for entry in entries:
            plan=self._prepare_add(entry['fields'],refs,raw,current,
                                   conflict_with=entry.get('conflict_with'),before_content=before_content)
            plans.append(plan)
            if plan.rejection is None and not plan.duplicates and not plan.conflicts:
                # The exact row shape of MemoryRepository._current after _insert_memory.
                m=dict(plan.candidate)
                m.update(user_id=user_id,version=m.get("version",1))
                m["latest_version"]=m["version"]
                m.update({k:plan.search[k] for k in ('embedding_model','dimension','vector_json')})
                current=sorted([*(dict(r,latest_version=m['version']) if r['logical_id']==m['logical_id'] else r for r in current if r['id'] not in plan.replacements),m],key=lambda r:r['id'])
        return plans,current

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
        if not raw: raise MemoryValidationError('至少需要一個來源。')
        search=self.embed(m)
        supported,reason,evidence,duplicate,conflict,replacements,_=self.evaluator.evaluate(
            m,search,[r for r in current if r['id'] not in members],raw)
        if not supported: raise MemoryValidationError('新記憶未獲來源支持：'+reason)
        if duplicate or conflict or replacements: raise MemoryValidationError('新記憶與衝突範圍外的記憶重複或衝突，請先處理。')
        return self.repository.commit_resolution(user_id,review,m['id'],decisions,new=m,search=search,evidence=evidence,refs=refs,sources=raw,current=current)
