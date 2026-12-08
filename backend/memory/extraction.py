""" Mori AI 資訊擷取模組 """
from __future__ import annotations

import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, PrivateAttr, ValidationError
from .prompts import EXTRACTION_PROMPT, PRODUCT_BATCH_PROMPT

class ExtractionError(Exception):
    """可安全顯示給前端的擷取錯誤，不包含金鑰或 SDK 回應細節。"""

    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status

class EventTime(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    start_date: str
    frequency: Literal['WEEKLY','MONTHLY'] | None = None
    interval_value: int = 1
    weekdays_json: list[int] | None = None
    day_of_month: int | None = None
    end_date: str | None = None
    timezone: str = 'Asia/Taipei'
    local_time: str | None = None

class ExtractedFact(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    content: str
    kind: Literal['event','status']
    event_time: EventTime | None = None
    source_quote: str
    source_message_id: str | None = None

class ExtractionResult(BaseModel):
    facts: list[ExtractedFact]
    _invalid_source_ids: list[str | None] = PrivateAttr(default_factory=list)


def _parse_result(content,*,strict):
    payload=json.loads(content)
    if not isinstance(payload,dict) or not isinstance(payload.get('facts'),list): raise ValueError('facts array required')
    result=ExtractionResult(facts=[])
    for row in payload['facts']:
        try:
            from .event_time import validate_fields
            fact=ExtractedFact(**row)
            validate_fields(dict(content=fact.content,kind=fact.kind,event_time=fact.event_time.model_dump() if fact.event_time else None))
            result.facts.append(fact)
        except (ValidationError,TypeError,ValueError):
            if strict: raise
            result._invalid_source_ids.append(row.get('source_message_id') if isinstance(row,dict) else None)
    return result

def validate_source_quotes(result: ExtractionResult, text: str) -> None:
    """每筆資訊的 source_quote 都必須逐字出現在使用者原文中。"""
    for fact in result.facts:
        quote = fact.source_quote
        if not quote.strip() or quote not in text:
            raise ExtractionError("AI 擷取的來源原文與輸入訊息不符，已丟棄此次結果。", status=502)


def extract_with_model(text: str, complete, *, validate_quotes: bool = True,
                       structured_output: bool = False) -> ExtractionResult:
    """透過注入的統一 complete 介面擷取；始終執行本地結構與來源驗證。

    structured_output=True 時由 ModelRouter/Adapter 選擇 native schema 或 prompt 模式。
    舊的自訂 complete callback 可維持原本的參數介面。
    """
    if not text or not text.strip():
        return ExtractionResult(facts=[])
    schema = ExtractionResult.model_json_schema()
    options = {"max_output_tokens": 3000}
    if structured_output:
        options.update(response_format={"type": "json_schema", "json_schema": {
            "name": "extraction_result", "strict": False, "schema": schema,
        }}, temperature=0.0)
    for attempt in range(2 if validate_quotes else 1):
        system = EXTRACTION_PROMPT if validate_quotes else PRODUCT_BATCH_PROMPT
        if not structured_output:
            system += f"\n只輸出符合此結構的 JSON：{schema}"
        raw = complete(system, text, **options)
        if raw is None:
            raise ExtractionError("請選擇可擷取資訊的聊天模型。", status=503)
        try:
            content = re.sub(r"^\x60\x60\x60(?:json)?\s*|\s*\x60\x60\x60$", "", raw.strip())
            result = _parse_result(content, strict=validate_quotes)
            if validate_quotes:
                validate_source_quotes(result, text)
            return result
        except ValueError:
            continue
        except ExtractionError:
            continue
    raise ExtractionError("模型的擷取格式或來源有誤，已保留待重試的訊息。")
