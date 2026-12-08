"""One semantic request per candidate; deterministic validation remains separate."""
from .models import MemoryValidationError
from .prompts import EVALUATOR_SYSTEM_PROMPT
from .source_checker import SourceChecker, model_json
from .conflict_detector import ConflictDetector
from .output_schema import memory_response_format


class MemoryEvaluator:
    def __init__(self, complete):
        self.complete = complete

    def evaluate(self, candidate, search, current, sources, *,
                 conflict_with=None, before_content=None, context=(), primary_source_id=None):
        if not sources:
            raise MemoryValidationError('至少需要一個來源。')
        top = ConflictDetector.shortlist(search, current, conflict_with)
        payload = ConflictDetector.payload(candidate, top, sources,
                                           conflict_with, before_content)
        if context or primary_source_id is not None:
            # Keep a single copy of each eligible user message in sources.
            source_indexes = {s['id']:i for i,s in enumerate(sources) if s.get('kind')=='message' and 'id' in s}
            payload['context'] = [
                dict(role='user',source_index=source_indexes[r['id']])
                if r['role']=='user' and r['id'] in source_indexes else r
                for r in context
            ]
            primary = [i for i,s in enumerate(sources) if s.get('kind')=='message' and s.get('id')==primary_source_id]
            if len(primary)!=1:
                raise MemoryValidationError('主要訊息來源不存在或重複。')
            payload['primary_source_index'] = primary[0]
        result = model_json(self.complete, EVALUATOR_SYSTEM_PROMPT, payload,
                            response_format=memory_response_format(len(top),len(sources)))
        supported, reason, evidence = SourceChecker.validate(result, sources)
        if not supported:
            return False, reason, [], [], [], {}, ''
        if primary_source_id is not None and not any(e.get('id')==primary_source_id for e in evidence):
            raise MemoryValidationError('記憶缺少主要訊息的引文。')
        duplicates, conflicts, replacements, question = ConflictDetector.validate(
            result, candidate, top, sources)
        if primary_source_id is not None and any(sources[r['source_index']].get('id')!=primary_source_id for r in replacements.values()):
            conflicts.extend(replacements)
            replacements={}
            question='請確認這是更正舊記憶，還是狀態發生變化？'
        return True, reason, evidence, duplicates, conflicts, replacements, question
