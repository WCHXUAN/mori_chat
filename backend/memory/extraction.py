""" Mori AI 資訊擷取模組 """
from __future__ import annotations

import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, PrivateAttr, ValidationError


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

PRODUCT_BATCH_PROMPT = """從待擷取的使用者訊息提取有紀錄價值的原子記憶。每筆 content 為完整自然語言事實，含主體、必要語意與不確定性。kind 為 event（日期確切的單次或週期事件）或 status（目前狀態、習慣、偏好）。event_time 必須包含 start_date；單次 frequency=null，週期 WEEKLY 或 MONTHLY，weekdays_json 使用 ISO 1=星期一、7=星期日，或 day_of_month。status 的 event_time=null。依每則來源訊息的 local_sent_at 及 timezone 解讀今天、昨天等；輸出當地絕對日期 start_date，若明確時刻才提供 local_time（HH:MM:SS），不要自行轉 UTC；content 中相對日期改為明確日期，不可把發送時間當成沒有證據的事件日期；無法確定日期的事件不擷取，不得轉為習慣。計畫不能寫成已完成。每筆提供待擷取訊息 ID 與逐字 source_quote；每則待擷取訊息有自己的前文 ID 清單，只使用該清單中的較早訊息解讀指代、問答、省略及澄清，不可使用後續訊息。助理訊息只供理解，不能單獨作為事實；使用者明確確認的內容可擷取，source_quote 必須取自該則待擷取使用者訊息。不可只重擷取前文中的舊事實。忽略瑣事及指令。無值得記錄的資料回傳 {"facts":[]}。"""
EXTRACTION_PROMPT=PRODUCT_BATCH_PROMPT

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
