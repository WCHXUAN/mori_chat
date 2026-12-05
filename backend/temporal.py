"""記憶版本的有效時間。既有日期代表台北時間當天零點。"""
from datetime import datetime, time
from zoneinfo import ZoneInfo

TAIPEI = ZoneInfo("Asia/Taipei")


def local_instant(value: str) -> datetime:
    point = datetime.fromisoformat(value)
    return point.astimezone(TAIPEI) if point.tzinfo else point.replace(tzinfo=TAIPEI)


def reference_time(value: str | None = None) -> datetime:
    if value is None:
        return datetime.now(TAIPEI)
    point = local_instant(value)
    if len(value) == 10:
        return datetime.combine(point.date(), time.max, tzinfo=TAIPEI)
    return point


def active_at(memory, point: datetime) -> bool:
    return (memory["status"] in ("current", "historical")
            and (not memory["valid_from"] or local_instant(memory["valid_from"]) <= point)
            and (not memory["valid_to"] or point < local_instant(memory["valid_to"])))


def successor_start(value: str, previous: str | None, *, observed: str | None = None) -> str:
    """日期明確時保留日期型；同日更新記錄具體的觀察時刻。"""
    point = local_instant(value)
    old = local_instant(previous) if previous else None
    if len(value) == 10 and old and point.date() == old.date():
        now = local_instant(observed) if observed else reference_time()
        if now.date() != point.date():
            raise ValueError("同一天有多個版本，請提供生效時間與時區。")
        point = now
        value = point.isoformat(timespec="microseconds")
    if old and point <= old:
        raise ValueError("新的生效時間必須晚於上一個版本。")
    return point.isoformat(timespec="microseconds") if len(value) != 10 else point.date().isoformat()
