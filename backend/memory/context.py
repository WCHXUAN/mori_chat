"""Bounded, server-selected dialogue context for memory writes."""
import re
from .models import SourceRef

CONTEXT_MESSAGES = 6
_NO_RECORD = re.compile(r"(?:不要|不用|不必|別|請勿).{0,8}(?:記住|記下|記錄|保存|儲存|存下)")

def no_record(text):
    return bool(_NO_RECORD.search(text))

def dialogue_refs(history, anchor_id):
    """Chronological context IDs and evidence refs; primary source comes last."""
    rows = [r for r in history if r.get('id') and r['id'] != anchor_id
            and r.get('role') in ('user', 'assistant')
            and not r['id'].startswith('U_CORR_')][-CONTEXT_MESSAGES:]
    rows = [r for r in rows if not no_record(r.get('text', ''))]
    ids = tuple(dict.fromkeys(r['id'] for r in rows))
    refs = tuple(SourceRef('message', mid) for mid in dict.fromkeys(
        r['id'] for r in rows if r['role'] == 'user'))
    return (*refs, SourceRef('message', anchor_id)), ids
