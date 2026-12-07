"""記憶版本的有效時間。既有日期代表台北時間當天零點。"""
from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo

TAIPEI = ZoneInfo("Asia/Taipei")


def local_instant(value: str) -> datetime:
    point = datetime.fromisoformat(value)
    if point.tzinfo is None:
        # Date-only values remain civil dates; legacy naive timestamps were UTC.
        point=point.replace(tzinfo=TAIPEI if len(value)==10 else timezone.utc)
    return point.astimezone(TAIPEI)


def reference_time(value: str | None = None) -> datetime:
    if value is None:
        return datetime.now(TAIPEI)
    point = local_instant(value)
    if len(value) == 10:
        return datetime.combine(point.date(), time.max, tzinfo=TAIPEI)
    return point


def active_at(memory, point: datetime) -> bool:
    return memory['status'] == 'current'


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


def utc_now_iso():
    return datetime.now(timezone.utc).isoformat()


def chat_clock(local_sent_at=None, timezone_name=None):
    """Client time is an offset-aware instant; zone identifies future DST rules."""
    try:
        zone = ZoneInfo(timezone_name or 'Asia/Taipei')
        if local_sent_at is None:
            point = datetime.now(zone)
        else:
            point = datetime.fromisoformat(local_sent_at)
            if point.tzinfo is None or point.utcoffset() is None:
                raise ValueError('offset required')
            if timezone_name and point.astimezone(zone).utcoffset() != point.utcoffset():
                raise ValueError('offset mismatch')
            if not timezone_name:
                # Older clients must supply both fields for non-Taipei zones.
                if point.astimezone(zone).utcoffset() != point.utcoffset():
                    raise ValueError('timezone required')
        return point.astimezone(timezone.utc).isoformat(), point.astimezone(zone).isoformat(), zone.key
    except (ValueError, TypeError, KeyError) as exc:
        raise ValueError('local_sent_at 必須含有效 UTC offset，且符合 timezone。') from exc


def message_local(row):
    row = dict(row)
    return row.get('local_sent_at') or local_instant(row['sent_at']).isoformat()
