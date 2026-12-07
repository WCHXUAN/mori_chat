import difflib
import json
from datetime import date
from .generator import parse_json
from .models import DiaryError
from .prompts import EDIT_SYSTEM_PROMPT
from ..memory.event_time import memory_local, source_rule


class DiaryEditor:
    def __init__(self, complete):
        self.complete = complete

    def analyze(self, diary, linked, related, content):
        """Analyze semantic edits only; never write memories or compute embeddings."""
        old = diary['content']
        by_id = {m['id']: m for m in related + linked}
        linked_ids = {m['id'] for m in linked}
        if not content.strip():
            return [{'action': 'unlink', 'memory_id': mid, 'reason': '清空日記'}
                    for mid in sorted(linked_ids)]
        diff = [{'old': old[a:b], 'new': content[c:d]}
                for tag, a, b, c, d in difflib.SequenceMatcher(None, old, content, autojunk=False).get_opcodes()
                if tag != 'equal']
        zone=diary.get('timezone','Asia/Taipei')
        payload = {'date': diary['entry_date'], 'timezone':zone,'old_content': old,
                   'new_content': content, 'changes': diff,
                   'linked_memories': [memory_local(m,zone) for m in linked], 'related_memories': [memory_local(m,zone) for m in related]}
        raw = self.complete(EDIT_SYSTEM_PROMPT, json.dumps(payload, ensure_ascii=False), max_output_tokens=3000)
        if raw is None:
            raise DiaryError('Mock 模式不支援語意編輯。', 503)
        ops = parse_json(raw).get('operations')
        seen, out = set(), []
        if not isinstance(ops, list):
            raise DiaryError('無效操作計畫。')
        for op in ops:
            if not isinstance(op, dict):
                raise DiaryError('無效操作。')
            action, mid, reason = op.get('action'), op.get('memory_id'), op.get('reason')
            if action not in ('add', 'update', 'delete', 'link', 'unlink') or not isinstance(reason, str) or not reason.strip():
                raise DiaryError('無效操作。')
            item = {'action': action, 'reason': reason}
            if action != 'add':
                if not isinstance(mid, str) or mid not in by_id or mid in seen:
                    raise DiaryError('無效或重複記憶 ID。')
                seen.add(mid)
                item['memory_id'] = mid
                if action in ('update', 'delete', 'unlink') and mid not in linked_ids:
                    raise DiaryError('不可修改未關聯記憶。')
                if action in ('update', 'delete') and by_id[mid]['status'] != 'current':
                    raise DiaryError('只能修正 current 記憶。')
                if action == 'link' and by_id[mid]['status'] not in ('current', 'historical'):
                    raise DiaryError('不可關聯失效或待確認記憶。')
            if action in ('add', 'update', 'delete'):
                fields = op.get('memory' if action == 'add' else 'changes')
                from ..memory.event_time import validate_fields
                if not isinstance(fields,dict) or not fields or set(fields)-{'content','kind','event_time'}:
                    raise DiaryError('無效記憶欄位。')
                if 'event_time' in fields:
                    fields=dict(fields,event_time=source_rule(fields['event_time'],zone))
                if action == 'add':
                    candidate=validate_fields(fields)
                else:
                    previous=by_id[mid]
                    candidate=validate_fields(dict({k:previous.get(k) for k in ('content','kind','event_time')},**fields))
                    if all(previous.get(k)==v for k,v in candidate.items()):
                        if action=='delete': raise DiaryError('否定記憶必須提供新的事實。')
                        continue
                    item['conflict_with']=mid
                item['fields'] = candidate
            out.append(item)
        return out
