"""Second pass: document-level source attribution, independent of the writer."""
import json
from .models import DiaryError, DiarySources
from .prompts import SOURCE_MATCH_SYSTEM_PROMPT
from ..memory.fingerprint import canonical
from ..memory.event_time import memory_local


def source_candidates(context):
    sources = {}
    seen = set()
    for prefix, kind, rows in (
        ('M', 'memory', context.memories),
        ('B', 'memory', context.background),
        ('C', 'message', context.messages),
    ):
        for i, row in enumerate(rows, 1):
            key = (kind, row['id'])
            if key in seen:
                continue
            if kind == 'memory' and row.get('status') not in (None, 'current', 'historical'):
                continue
            if kind == 'message' and row.get('role', 'user') != 'user':
                continue
            seen.add(key)
            if kind == 'memory':
                data = memory_local(canonical(row),context.timezone_name,context.day)
                text = row['content']
            else:
                from ..temporal import message_local
                data = {'sent_at': message_local(row)}
                text = row['text']
            sources[f'{prefix}{i}'] = {'id': row['id'], 'kind': kind, 'data': data, 'text': text}
    return sources


class DiarySourceMatcher:
    def __init__(self, complete):
        self.complete = complete

    def match(self, context, content, *, mock=False):
        if not content.strip():
            return DiarySources()
        candidates = source_candidates(context)
        if not candidates:
            return DiarySources()
        if mock:
            # Mock writer emits verbatim values and messages; no semantic inference.
            keys = [ref for ref, row in candidates.items() if row['text'].strip() and row['text'] in content]
        else:
            from .generator import parse_json
            payload = {'date': context.day.isoformat(), 'timezone':context.timezone_name,'content': content,
                       'sources': [dict(ref=ref, source_kind=row['kind'], **row['data'], text=row['text'])
                                   for ref, row in candidates.items()]}
            raw = self.complete(SOURCE_MATCH_SYSTEM_PROMPT, json.dumps(payload, ensure_ascii=False), max_output_tokens=4000)
            matches = parse_json(raw).get('matches')
            if not isinstance(matches, list):
                raise DiaryError('無效的日記來源辨識結果。')
            keys = []
            for item in matches:
                if not isinstance(item, dict):
                    raise DiaryError('無效的日記來源項目。')
                ref = item.get('ref')
                if not isinstance(ref, str) or ref not in candidates or ref in keys:
                    raise DiaryError('日記來源包含不存在或重複的代號。')
                diary_quote, source_quote = item.get('diary_quote'), item.get('source_quote')
                if (not isinstance(diary_quote, str) or not diary_quote.strip() or diary_quote not in content
                    or not isinstance(source_quote, str) or not source_quote.strip()
                    or source_quote not in candidates[ref]['text']):
                    raise DiaryError('日記來源引文無法核對。')
                keys.append(ref)
        return DiarySources(
            sorted({candidates[k]['id'] for k in keys if candidates[k]['kind'] == 'memory'}),
            sorted({candidates[k]['id'] for k in keys if candidates[k]['kind'] == 'message'}),
        )
