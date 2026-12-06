"""Canonical, order-independent content hashes, independent of row IDs."""
import hashlib
import json

FIELDS = ('content','kind','event_time')

def canonical(memory):
    from .event_time import normalize_rule
    result = {k: memory.get(k) for k in FIELDS}
    rule = result["event_time"]
    if rule is not None:
        result["event_time"] = normalize_rule({k: v for k,v in rule.items() if k not in ("id", "user_id", "memory_id")})
    return result

def stable_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)

def memory_fingerprint(memory):
    return hashlib.sha256(stable_json(canonical(memory)).encode('utf-8')).hexdigest()

def memories_fingerprint(memories):
    # Include invalid links, rather than silently treating them as valid content.
    values = sorted({stable_json({'content':canonical(m), 'invalid':m.get('status') in ('corrected','pending')}) for m in memories})
    return hashlib.sha256(stable_json(values).encode('utf-8')).hexdigest()
