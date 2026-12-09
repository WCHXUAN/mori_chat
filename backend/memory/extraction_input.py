"""Model-facing extraction payloads; database IDs never leave the caller."""
from datetime import datetime
from zoneinfo import ZoneInfo
from ..temporal import message_local, chat_clock
from .context import no_record


def build_batch_payload(chunk, windows):
    """Independent index namespaces: context index and target/source index.

    An earlier target may also be a context row for a later target. Context
    text is shared across windows, but only listed indices may be consulted.
    """
    context, targets, by_id = [], [], {}
    for index, message in enumerate(chunk):
        refs = []
        for row in windows[message['id']]:
            if no_record(row['text']):
                continue
            mid = row['id']
            if mid not in by_id:
                by_id[mid] = len(context)
                context.append(dict(index=len(context), role=row['role'], text=row['text'],
                                    local_sent_at=message_local(row), timezone=row['timezone']))
            refs.append(by_id[mid])
        targets.append(dict(index=index, text=message['text'],
                            local_sent_at=message_local(message), timezone=message['timezone'],
                            context_indices=refs))
    return {'context': context, 'targets': targets}


def preview_payload(text, *, local_sent_at=None, timezone_name=None):
    if not isinstance(text, str):
        raise ValueError('預覽 text 必須為字串。')
    _, local, zone = chat_clock(local_sent_at, timezone_name)
    return {'context': [], 'targets': [dict(index=0, text=text, local_sent_at=local,
                                           timezone=zone, context_indices=[])] if text.strip() else []}


def validate_payload(payload):
    """Validate the internal model input and index contract before any call."""
    if not isinstance(payload, dict) or set(payload) != {'context', 'targets'}:
        raise ValueError('擷取輸入必須包含 context 與 targets。')
    context, targets = payload['context'], payload['targets']
    if not isinstance(context, list) or not isinstance(targets, list):
        raise ValueError('context 與 targets 必須為陣列。')
    for rows, extra in ((context, {'role'}), (targets, {'context_indices'})):
        for i, row in enumerate(rows):
            if (not isinstance(row, dict) or set(row) != {'index', 'text', 'local_sent_at', 'timezone'} | extra
                    or type(row['index']) is not int or row['index'] != i
                    or not isinstance(row['text'], str) or not isinstance(row['timezone'], str)
                    or not isinstance(row['local_sent_at'], str)):
                raise ValueError('無效的擷取輸入訊息。')
            point = datetime.fromisoformat(row['local_sent_at'])
            if point.utcoffset() is None:
                raise ValueError('擷取訊息時間須包含 UTC offset。')
            ZoneInfo(row['timezone'])
            if rows is context and row['role'] not in ('user', 'assistant'):
                raise ValueError('無效的上下文角色。')
    for target in targets:
        indices = target['context_indices']
        if (not isinstance(indices, list) or any(type(i) is not int or not 0 <= i < len(context) for i in indices)
                or len(indices) != len(set(indices))):
            raise ValueError('無效的 context_indices。')
        instant = datetime.fromisoformat(target['local_sent_at'])
        if any(datetime.fromisoformat(context[i]['local_sent_at']) > instant for i in indices):
            raise ValueError('不得使用未來訊息作為上下文。')
    return payload
