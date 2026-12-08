# -*- coding: utf-8 -*-
"""Mori 記憶工具：供聊天代理或 API 呼叫的查詢與寫入介面。"""
from __future__ import annotations

import ast
import calendar
import math
import operator
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from typing import Any

from .database import db_record_tool_source
from .memory.service import MemoryService
from .memory.repository import MemoryRepository
from .memory.retrieval import hybrid_search
from .temporal import local_instant

# 工具定義每次請求都會送給模型，描述越短越省 token；順序與內容也請保持穩定，
# 讓供應商的 prompt caching（相同前綴）能命中。
AGENT_TOOL_DEFINITIONS = [
    {
        "name": "search_memories",
        "description": "搜尋使用者的長期記憶（過去提過的偏好、人物、事件、日期、地點）。",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "查詢內容"},
                "mode": {"type": "string", "enum": ["current", "at_date", "original", "revision_history"], "description": "目前、指定日期、最早有效版本或含已更正資料的修訂歷程"},
                "query_date": {"type": "string", "description": "YYYY-MM-DD，at_date 模式用"},
                "top_k": {"type": "integer", "description": "回傳筆數 1-10"}
            },
            "required": ["query"]
        }
    },
    {
        "name": "write_memory",
        "description": "紀錄使用者明確表達的偏好、習慣、近期狀態及生活事件；可結合近期對話理解確認、指代或補充，不需明確要求記住。不得儲存推測或未獲確認的助理發話。",
        "parameters": {
            "type": "object",
            "properties": {
                "content": {"type":"string","description":"完整原子事實"},
                "kind": {"type":"string","enum":["event","status"]},
                "event_time": {"type":"object","description":"event 必填，單次 start_date=YYYY-MM-DD；週期 frequency=WEEKLY/MONTHLY、weekdays_json=ISO星期數字陣列或 day_of_month。status 省略。","properties":{"start_date":{"type":"string"},"local_time":{"type":"string","description":"明確當地時間 HH:MM:SS，未知則省略"},"frequency":{"type":"string","enum":["WEEKLY","MONTHLY"]},"weekdays_json":{"type":"array","items":{"type":"integer"}},"day_of_month":{"type":"integer"},"interval_value":{"type":"integer"},"end_date":{"type":"string"}}}
            },
            "required": ["content", "kind"]
        }
    },
    {
        "name": "get_date_info",
        "description": "查詢日期的星期、週數、距今天數及目前時間；省略日期即查今天。",
        "parameters": {
            "type": "object",
            "properties": {
                "date": {"type": "string", "description": "YYYY-MM-DD"},
                "timezone_name": {"type": "string", "description": "預設 Asia/Taipei"}
            }
        }
    },
    {
        "name": "search_holidays",
        "description": "查詢節日與國定假日（預設台灣），可依年份、日期範圍或名稱篩選。",
        "parameters": {
            "type": "object",
            "properties": {
                "year": {"type": "integer", "description": "年份，如 2026"},
                "start_date": {"type": "string", "description": "YYYY-MM-DD"},
                "end_date": {"type": "string", "description": "YYYY-MM-DD"},
                "keyword": {"type": "string", "description": "節日名稱關鍵字"},
                "country": {"type": "string", "description": "國家代碼，預設 TW"}
            }
        }
    },
    {
        "name": "calculate",
        "description": "計算純數學算式，支援 + - * / // % ** 與括號。",
        "parameters": {
            "type": "object",
            "properties": {
                "expression": {"type": "string", "description": "算式"}
            },
            "required": ["expression"]
        }
    }
]

# 相容原先只包含記憶工具的匯入名稱；清單現在包含全部代理工具。
def search_memories(db_path: str, user_id: str, query: str,
                    mode: str = "current", query_date: str | None = None,
                    top_k: int = 5, timezone_name="Asia/Taipei") -> dict[str, Any]:
    if not isinstance(query, str) or not query.strip():
        raise ValueError("記憶查詢內容不可為空。")
    if mode not in ("current", "at_date", "original", "revision_history"):
        raise ValueError("不支援的記憶查詢模式。")
    top_k = max(1, min(int(top_k), 10))
    hits = hybrid_search(db_path, query.strip(), mode=mode, query_date=query_date,
                         top_k=top_k, user_id=user_id, allow_mock=False, timezone_name=timezone_name)
    from .memory.event_time import memory_local
    hits=[memory_local(h,timezone_name,query_date) for h in hits]
    return {"status": "ok", "count": len(hits), "memories": [
        {k: h.get(k) for k in ("id", "logical_id", "content", "kind", "event_time", "status", "version", "recorded_at", "rrf_score", "eligible")}
        for h in hits
    ]}


def write_memory(db_path,user_id,content,kind,event_time=None,*,source_text,memory_service,local_sent_at=None,timezone_name=None,history=()):
    if memory_service is None: raise ValueError('缺少 MemoryService。')
    from .memory.context import dialogue_refs, no_record
    if no_record(source_text):
        raise ValueError('使用者要求不要紀錄此資訊。')
    from .memory.event_time import validate_fields, source_rule
    from .temporal import chat_clock
    utc, local, zone=chat_clock(local_sent_at,timezone_name)
    fields=validate_fields(dict(content=content,kind=kind,event_time=source_rule(event_time,zone)))
    sid=db_record_tool_source(db_path,user_id,source_text,utc,local,zone)
    refs, context_ids = dialogue_refs(history, sid)
    r=memory_service.add_memory(user_id,fields,refs,context_message_ids=context_ids,primary_source_id=sid)
    return dict(status='ok',outcome=r.status,memory_id=r.memory_id,review_id=r.review_id,reason=r.reason,source_message_id=sid)


def get_date_info(date: str | None = None,
                  timezone_name: str = "Asia/Taipei") -> dict[str, Any]:
    """回傳指定時區中的日期資訊。"""
    try:
        tz = ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError:
        raise ValueError(f"不支援的時區：{timezone_name}") from None
    today = datetime.now(tz).date()
    try:
        target = datetime.strptime(date, "%Y-%m-%d").date() if date else today
    except ValueError:
        raise ValueError("date 必須使用 YYYY-MM-DD 格式。") from None
    weekday_names = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]
    return {
        "status": "ok",
        "date": target.isoformat(),
        "timezone": timezone_name,
        "year": target.year,
        "month": target.month,
        "day": target.day,
        "weekday": weekday_names[target.weekday()],
        "weekday_number": target.isoweekday(),
        "iso_week": target.isocalendar().week,
        "day_of_year": target.timetuple().tm_yday,
        "is_weekend": target.weekday() >= 5,
        "days_from_today": (target - today).days,
        "now": datetime.now(tz).strftime("%H:%M"),
    }


def get_today(timezone_name="Asia/Taipei"):
    return {"today": datetime.now(ZoneInfo(timezone_name)).isoformat()}


def search_holidays(year: int | None = None, start_date: str | None = None,
                    end_date: str | None = None, keyword: str | None = None,
                    country: str = "TW") -> dict[str, Any]:
    """以 holidays 套件查詢國定假日；預設查詢台灣。"""
    try:
        import holidays
    except ImportError:
        raise RuntimeError("尚未安裝節日資料套件，請執行 pip install -r requirements.txt。") from None

    if not isinstance(country, str) or not country.strip():
        raise ValueError("country 不可為空，請使用國家代碼，例如 TW。")
    if start_date and not end_date:
        end_date = start_date
    if end_date and not start_date:
        start_date = end_date
    try:
        start = datetime.strptime(start_date, "%Y-%m-%d").date() if start_date else None
        end = datetime.strptime(end_date, "%Y-%m-%d").date() if end_date else None
    except ValueError:
        raise ValueError("日期範圍必須使用 YYYY-MM-DD 格式。") from None
    if start and end and end < start:
        raise ValueError("end_date 不可早於 start_date。")
    if start and end and (end - start).days > 366:
        raise ValueError("單次日期範圍最多查詢 367 天。")

    if start and end:
        years = range(start.year, end.year + 1)
    else:
        target_year = int(year) if year is not None else datetime.now(ZoneInfo("Asia/Taipei")).year
        if target_year < 1900 or target_year > 2100:
            raise ValueError("year 必須介於 1900 至 2100。")
        years = [target_year]
    try:
        try:
            calendar_data = holidays.country_holidays(
                country.strip().upper(), years=list(years), language="zh_TW"
            )
        except TypeError:
            # 相容未提供 language 參數的較舊 holidays 版本。
            calendar_data = holidays.country_holidays(
                country.strip().upper(), years=list(years)
            )
    except Exception as exc:
        raise ValueError(f"無法取得 {country.upper()} 的節日資料：{type(exc).__name__}") from None

    results = []
    for holiday_date, holiday_name in sorted(calendar_data.items()):
        if start and holiday_date < start:
            continue
        if end and holiday_date > end:
            continue
        if keyword and keyword.casefold() not in str(holiday_name).casefold():
            continue
        results.append({"date": holiday_date.isoformat(), "name": str(holiday_name),
                        "weekday": ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"][holiday_date.weekday()]})
    return {"status": "ok", "country": country.strip().upper(),
            "count": len(results), "holidays": results}


_ALLOWED_BINARY = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod, ast.Pow: operator.pow,
}
_ALLOWED_UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg}


def calculate(expression: str) -> dict[str, Any]:
    """只解譯數字與白名單運算子，不使用 eval。"""
    if not isinstance(expression, str) or not expression.strip():
        raise ValueError("expression 不可為空。")
    if len(expression) > 200:
        raise ValueError("算式長度不可超過 200 個字元。")
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError:
        raise ValueError("算式格式不正確。") from None

    def visit(node):
        if isinstance(node, ast.Expression):
            return visit(node.body)
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            value = node.value
            if not math.isfinite(value) or abs(value) > 10**100:
                raise ValueError("數值超出允許範圍。")
            return value
        if isinstance(node, ast.BinOp) and type(node.op) in _ALLOWED_BINARY:
            left, right = visit(node.left), visit(node.right)
            if isinstance(node.op, ast.Pow) and abs(right) > 100:
                raise ValueError("次方指數不可超過 100。")
            result = _ALLOWED_BINARY[type(node.op)](left, right)
            if isinstance(result, complex) or not math.isfinite(result) or abs(result) > 10**100:
                raise ValueError("計算結果超出允許範圍。")
            return result
        if isinstance(node, ast.UnaryOp) and type(node.op) in _ALLOWED_UNARY:
            return _ALLOWED_UNARY[type(node.op)](visit(node.operand))
        raise ValueError("只允許數字、括號及 + - * / // % ** 運算子。")

    try:
        result = visit(tree)
    except ZeroDivisionError:
        raise ValueError("除數不可為零。") from None
    except (OverflowError, ValueError) as exc:
        if isinstance(exc, ValueError):
            raise
        raise ValueError("計算結果超出允許範圍。") from None
    if isinstance(result, float) and result.is_integer():
        result = int(result)
    return {"status": "ok", "expression": expression.strip(), "result": result}


def execute_agent_tool(db_path: str, user_id: str, name: str,
                       arguments: dict[str, Any], *, source_text: str | None = None, memory_service=None, local_sent_at=None, timezone_name=None, history=()) -> dict[str, Any]:
    """執行工具；使用者 ID 一律取自已驗證的登入 Session。"""
    if not isinstance(arguments, dict):
        raise ValueError("工具參數必須是 JSON 物件。")
    if {"user_id", "db_path", "source_text", "history", "context_message_ids", "primary_source_id"} & arguments.keys():
        raise ValueError("不可在工具參數中指定使用者或資料庫。")
    if name == "search_memories":
        return search_memories(db_path, user_id, **arguments, timezone_name=timezone_name or "Asia/Taipei")
    if name == "write_memory":
        if not source_text:
            raise ValueError("缺少目前使用者訊息。")
        return write_memory(db_path, user_id, **arguments, source_text=source_text,memory_service=memory_service,local_sent_at=local_sent_at,timezone_name=timezone_name,history=history)
    if name == "today":  # 已從模型工具清單移除（由 get_date_info 取代），保留供舊呼叫端使用
        return get_today(timezone_name or "Asia/Taipei")
    if name == "get_date_info":
        return get_date_info(**dict({"timezone_name":timezone_name or "Asia/Taipei"},**arguments))
    if name == "search_holidays":
        return search_holidays(**arguments)
    if name == "calculate":
        return calculate(**arguments)
    raise ValueError("未知的代理工具。")
