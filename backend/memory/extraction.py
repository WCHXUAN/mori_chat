""" Mori AI 資訊擷取模組 """
from __future__ import annotations

import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, PrivateAttr, ValidationError
from .extraction_input import preview_payload, validate_payload
from .event_time import validate_fields, source_rule
from .models import MemoryValidationError
 
from .prompts import EXTRACTION_PROMPT, PRODUCT_BATCH_PROMPT

class ExtractionError(Exception):
    """Safe extraction error, without credentials or SDK response details."""

    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status

class EventTime(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    start_date: str
    frequency: Literal['WEEKLY','MONTHLY'] | None = None
    interval_value: int = 1
    weekdays_json: list[int] | None = None
    day_of_month: int | None = None
    end_date: str | None = None
    timezone: str = 'Asia/Taipei'
    local_time: str | None = None

class ExtractedFact(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    content: str
    kind: Literal['event', 'status']
    event_time: EventTime | None = None
    source_quote: str
    source_index: int

class ExtractionResult(BaseModel):
    facts: list[ExtractedFact]
    _invalid_source_ids: list[str | None] = PrivateAttr(default_factory=list)


def extraction_response_format(target_count):
    if type(target_count) is not int or target_count < 1:
        raise ValueError('target_count 必須為正整數。')
    schema = ExtractionResult.model_json_schema()
    fact = schema['$defs']['ExtractedFact']
    fact['properties']['source_index'] = {'type': 'integer', 'enum': list(range(target_count))}
    return {'type': 'json_schema', 'json_schema': {
        'name': 'extraction_result', 'strict': False, 'schema': schema,
    }}


def _parse_result(content, targets, *, strict):
    payload = json.loads(content)
    if not isinstance(payload, dict) or set(payload) != {'facts'} or not isinstance(payload['facts'], list):
        raise ValueError('facts array required')
    result = ExtractionResult(facts=[])
    for row in payload['facts']:
        index = row.get('source_index') if isinstance(row, dict) else None
        reason = 'invalid_source_index'
        try:
            if type(index) is not int or not 0 <= index < len(targets):
                raise ValueError(reason)
            reason = 'invalid_fact_fields'
            fact = ExtractedFact.model_validate(row)
            reason = 'invalid_source_quote'
            if not fact.source_quote.strip() or fact.source_quote not in targets[index]['text']:
                raise ValueError(reason)
            reason = 'invalid_event_or_memory_fields'
            rule = fact.event_time.model_dump() if fact.event_time else None
            validate_fields(dict(content=fact.content, kind=fact.kind,
                                 event_time=source_rule(rule, targets[index]['timezone'])))
            result.facts.append(fact)
        except (ValidationError, TypeError, ValueError, MemoryValidationError):
            if strict:
                raise
            result._invalid_facts.append(dict(source_index=index, reason=reason))
    return result


def validate_source_quotes(result: ExtractionResult, text: str) -> None:
    """Compatibility helper for the single-target preview."""
    for fact in result.facts:
        if fact.source_index != 0 or not fact.source_quote.strip() or fact.source_quote not in text:
            raise ExtractionError('AI 擷取的來源原文與輸入訊息不符，已丟棄此次結果。')


def extract_with_model(text: str | dict, complete, *, validate_quotes: bool = True,
                       structured_output: bool = True) -> ExtractionResult:
    """Batch callbacks receive serialized JSON; preview text is wrapped as target 0.

    Batch mode keeps valid facts and reports invalid rows for retry. Preview
    mode retries invalid outputs once and never returns partially valid results.
    """
    if isinstance(text, dict):
        payload = text
    elif validate_quotes:
        payload = preview_payload(text)
    else:
        payload = json.loads(text)
    validate_payload(payload)
    targets = payload['targets']
    if not targets:
        return ExtractionResult(facts=[])
    response_format = extraction_response_format(len(targets))
    options = {'max_output_tokens': 3000}
    if structured_output:
        options.update(response_format=response_format, temperature=0.0)
    system = PRODUCT_BATCH_PROMPT
    if not structured_output:
        system += '\n只輸出符合此結構的 JSON：' + json.dumps(response_format['json_schema']['schema'], ensure_ascii=False)
    user = json.dumps(payload, ensure_ascii=False, separators=(',', ':'))
    for _ in range(2 if validate_quotes else 1):
        raw = complete(system, user, **options)
        if raw is None:
            raise ExtractionError('請選擇可擷取資訊的聊天模型。', status=503)
        try:
            content = re.sub(r'^\x60\x60\x60(?:json)?\s*|\s*\x60\x60\x60$', '', raw.strip())
            return _parse_result(content, targets, strict=validate_quotes)
        except (ValueError, TypeError, MemoryValidationError):
            continue
    raise ExtractionError('模型的擷取格式或來源有誤，已保留待重試的訊息。')
