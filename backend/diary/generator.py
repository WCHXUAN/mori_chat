import json
import re
from .models import GeneratedDiary, DiaryError
from .prompts import SYSTEM_PROMPT

def parse_json(raw):
    try:
        result = json.loads(re.sub(r'^```(?:json)?\s*|\s*```$', '', raw.strip()))
        if not isinstance(result, dict): raise ValueError()
        return result
    except (ValueError, AttributeError) as exc:
        raise DiaryError('模型回傳格式不正確。') from exc

class DiaryGenerator:
    def __init__(self, complete): self.complete = complete
    def generate(self, context):
        refs = {f'{prefix}{i}': m for prefix, rows in [('M',context.memories),('B',context.background)] for i,m in enumerate(rows,1)}
        payload = {'date':context.day.isoformat(),'memories':[dict(m,ref=k) for k,m in refs.items()], 'messages':context.messages}
        if not context.memories and not context.messages: return GeneratedDiary('我的日記','',[])
        raw = self.complete(SYSTEM_PROMPT,json.dumps(payload,ensure_ascii=False),max_output_tokens=2500)
        if raw is None:
            return GeneratedDiary('我的日記','\n\n'.join([m['value'] for m in context.memories]+[m['text'] for m in context.messages]),[m['id'] for m in context.memories],'mock')
        d = parse_json(raw); content=d.get('content'); keys=d.get('memory_refs'); title=d.get('title')
        if not isinstance(content,str) or not isinstance(keys,list) or any(not isinstance(k,str) or k not in refs for k in keys): raise DiaryError('無效的日記內容或記憶關聯。')
        return GeneratedDiary(title[:20] if isinstance(title,str) and title.strip() else '我的日記',content.strip(),sorted({refs[k]['id'] for k in keys}) if content.strip() else [])
