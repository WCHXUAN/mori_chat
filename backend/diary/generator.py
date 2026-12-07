import json
import re
from .models import GeneratedDiary, DiaryError
from .prompts import SYSTEM_PROMPT
from .source_matcher import DiarySourceMatcher
from ..memory.fingerprint import canonical
from ..memory.event_time import memory_local
from ..temporal import message_local

PROMPT_VERSION = 'diary-v5'
GENERATORS = {PROMPT_VERSION, PROMPT_VERSION + '-mock'}


def parse_json(raw):
    try:
        result = json.loads(re.sub(r'^```(?:json)?\s*|\s*```$', '', raw.strip()))
        if not isinstance(result, dict):
            raise ValueError()
        return result
    except (ValueError, AttributeError, TypeError) as exc:
        raise DiaryError('模型回傳格式不正確。') from exc


class DiaryGenerator:
    def __init__(self, complete, *, source_matcher=None):
        self.complete = complete
        self.source_matcher = source_matcher or DiarySourceMatcher(complete)

    def generate(self, context):
        def memory_rows(rows):
            return [memory_local(canonical(m),context.timezone_name,context.day) for m in rows
                    if m.get('status') in (None, 'current', 'historical')]
        payload = {'date': context.day.isoformat(),'timezone':context.timezone_name,
                   'daily_memories': memory_rows(context.memories),
                   'background_memories': memory_rows(context.background),
                   'messages': [{'sent_at': message_local(m), 'text': m['text']} for m in context.messages
                                if m.get('role', 'user') == 'user']}
        if not payload['daily_memories'] and not payload['messages']:
            return GeneratedDiary('我的日記', '', [])
        raw = self.complete(SYSTEM_PROMPT, json.dumps(payload, ensure_ascii=False), max_output_tokens=2500)
        if raw is None:
            title = '我的日記'
            content = '\n\n'.join([m['content'] for m in payload['daily_memories']]
                                  + [m['text'] for m in payload['messages']]).strip()
            mock = True
        else:
            data = parse_json(raw)
            content, title = data.get('content'), data.get('title')
            if not isinstance(content, str):
                raise DiaryError('無效的日記內容。')
            content = content.strip()
            title = title.strip()[:20] if isinstance(title, str) and title.strip() else '我的日記'
            mock = False
        # Ignore any unsolicited memory_refs in stage one. Only stage two decides links.
        sources = self.source_matcher.match(context, content, mock=mock)
        return GeneratedDiary(title, content, sources.memory_ids,
                              PROMPT_VERSION + '-mock' if mock else PROMPT_VERSION,
                              sources.message_ids)
