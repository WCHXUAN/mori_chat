"""One semantic request per candidate; deterministic validation remains separate."""
from .models import MemoryValidationError
from .prompts import EVALUATOR_SYSTEM_PROMPT
from .source_checker import SourceChecker, model_json
from .conflict_detector import ConflictDetector


class MemoryEvaluator:
    def __init__(self, complete):
        self.complete = complete

    def evaluate(self, candidate, search, current, sources, *,
                 conflict_with=None, before_content=None):
        if not sources:
            raise MemoryValidationError('至少需要一個來源。')
        top = ConflictDetector.shortlist(search, current, conflict_with)
        payload = ConflictDetector.payload(candidate, top, sources,
                                           conflict_with, before_content)
        result = model_json(self.complete, EVALUATOR_SYSTEM_PROMPT, payload)
        supported, reason, evidence = SourceChecker.validate(result, sources)
        if not supported:
            return False, reason, [], [], [], {}, ''
        duplicates, conflicts, replacements, question = ConflictDetector.validate(
            result, candidate, top, sources)
        return True, reason, evidence, duplicates, conflicts, replacements, question
