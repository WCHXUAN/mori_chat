import json
from .models import MemoryValidationError
from .prompts import SOURCE_SYSTEM_PROMPT

def model_json(complete, system, payload, *, response_format=None):
    options = {"max_output_tokens": 2500}
    if response_format is not None:
        options["response_format"] = response_format
    raw = complete(system, json.dumps(payload, ensure_ascii=False), **options)
    if not isinstance(raw, str):
        raise MemoryValidationError('模型沒有回傳 JSON。')
    raw = raw.strip()
    if raw.startswith('```') and raw.endswith('```'):
        raw = raw.partition('\n')[2][:-3].strip()
    try:
        obj = json.loads(raw)
    except ValueError as exc:
        raise MemoryValidationError('模型回傳無效 JSON。') from exc
    if not isinstance(obj, dict):
        raise MemoryValidationError('模型回傳必須為物件。')
    return obj

class SourceChecker:
    def __init__(self, complete):
        self.complete = complete

    def check(self, candidate, sources):
        if not sources:
            raise MemoryValidationError('至少需要一個來源。')
        result = model_json(self.complete, SOURCE_SYSTEM_PROMPT, {'candidate':candidate,'sources':sources})
        return self.validate(result, sources)

    @staticmethod
    def validate(result, sources):
        if type(result.get('supported')) is not bool or not isinstance(result.get('reason'), str):
            raise MemoryValidationError('來源檢查格式錯誤。')
        if not result['supported']:
            return False, result['reason'], []
        evidence = result.get('evidence')
        if not isinstance(evidence,list) or not evidence:
            raise MemoryValidationError('缺少來源引文。')
        verified = []
        for e in evidence:
            if not isinstance(e,dict):
                raise MemoryValidationError('引文格式錯誤。')
            i, q = e.get('source_index'), e.get('quote')
            if type(i) is not int or not 0 <= i < len(sources) or not isinstance(q,str) or not q.strip() or q not in sources[i]['text']:
                raise MemoryValidationError('引文不在實際來源中。')
            verified.append(dict(sources[i], quote=q))
        return True, result['reason'], verified
