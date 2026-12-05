"""Canonical, order-independent content hashes, independent of row IDs."""
import hashlib
import json

FIELDS = ('topic_id', 'subject_id', 'relation', 'value', 'modality',
          'temporal_scope', 'valid_from', 'valid_to')

def canonical(memory):
    return {k: memory.get(k) for k in FIELDS}

def stable_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)

def memory_fingerprint(memory):
    return hashlib.sha256(stable_json(canonical(memory)).encode('utf-8')).hexdigest()

def memories_fingerprint(memories):
    # Include invalid links, rather than silently treating them as valid content.
    values = sorted({stable_json({'content':canonical(m), 'invalid':m.get('status') in ('corrected','pending')}) for m in memories})
    return hashlib.sha256(stable_json(values).encode('utf-8')).hexdigest()
