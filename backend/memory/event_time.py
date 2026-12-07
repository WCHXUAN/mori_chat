"""Canonical event rules; calendar dates are local, end_date is exclusive."""
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
from .models import MemoryValidationError

def normalize_rule(rule):
    try:
        allowed={'frequency','interval_value','weekdays_json','day_of_month','start_date','end_date','timezone','local_time','start_at_utc','end_at_utc'}
        if not isinstance(rule,dict) or set(rule)-allowed: raise ValueError()
        start=date.fromisoformat(rule['start_date']); end=date.fromisoformat(rule['end_date']) if rule.get('end_date') else None
        frequency=rule.get('frequency'); interval=rule.get('interval_value',1)
        weekdays=rule.get('weekdays_json'); dom=rule.get('day_of_month'); tz=rule.get('timezone','Asia/Taipei')
        zone=ZoneInfo(tz)
        clock=time.fromisoformat(rule['local_time']) if rule.get('local_time') else None
        if clock is not None and clock.tzinfo is not None: raise ValueError()
        if end and end<=start or type(interval) is not int or interval<1: raise ValueError()
        if frequency is None:
            if weekdays is not None or dom is not None or interval!=1 or end is not None: raise ValueError()
        elif frequency=='WEEKLY':
            if not isinstance(weekdays,list) or not weekdays or any(type(d) is not int or not 1<=d<=7 for d in weekdays) or dom is not None: raise ValueError()
            weekdays=sorted(set(weekdays))
        elif frequency=='MONTHLY':
            if type(dom) is not int or not 1<=dom<=31 or weekdays is not None: raise ValueError()
        else: raise ValueError()
        # Date-only means a local calendar day, not an asserted midnight event.
        def utc_at(day, clock_value):
            wall=datetime.combine(day, clock_value)
            point=wall.replace(tzinfo=zone)
            utc=point.astimezone(timezone.utc)
            if clock is not None and clock_value == clock:
                alternate=wall.replace(tzinfo=zone,fold=1)
                if utc.astimezone(zone).replace(tzinfo=None)!=wall or alternate.utcoffset()!=point.utcoffset():
                    raise ValueError('ambiguous or nonexistent local time')
            return utc.isoformat()
        start_utc=utc_at(start,clock or time.min)
        end_utc=utc_at(end or (start+timedelta(days=1)),time.min) if end or (frequency is None and clock is None) else None
        for key, expected in (('start_at_utc',start_utc),('end_at_utc',end_utc)):
            if rule.get(key) is not None and rule[key]!=expected:
                raise ValueError('UTC event time does not match local rule')
        return dict(start_at_utc=start_utc,end_at_utc=end_utc,local_time=clock.isoformat() if clock else None,frequency=frequency,interval_value=interval,weekdays_json=weekdays,day_of_month=dom,start_date=start.isoformat(),end_date=end.isoformat() if end else None,timezone=tz)
    except (ValueError,TypeError,KeyError) as exc:
        raise MemoryValidationError('event_time 日期或週期規則不正確。') from exc

def validate_fields(fields):
    if not isinstance(fields,dict) or set(fields)-{'content','kind','event_time'} or not isinstance(fields.get('content'),str) or not fields['content'].strip() or fields.get('kind') not in ('event','status'):
        raise MemoryValidationError('記憶必須包含 content、kind。')
    rule=fields.get('event_time')
    if fields['kind']=='status' and rule is not None: raise MemoryValidationError('status 不得有 event_time。')
    if fields['kind']=='event': rule=normalize_rule(rule)
    return dict(content=fields['content'].strip(),kind=fields['kind'],event_time=rule)

def _matches_source_day(rule,day):
    if not rule: return False
    d=date.fromisoformat(day) if isinstance(day,str) else day
    start=date.fromisoformat(rule['start_date']); end=date.fromisoformat(rule['end_date']) if rule.get('end_date') else None
    if d<start or end and d>=end: return False
    f=rule['frequency']; interval=rule['interval_value']
    if f is None: return d==start
    if f=='WEEKLY': return d.isoweekday() in rule['weekdays_json'] and ((d-start).days+start.weekday())//7 % interval==0
    return d.day==rule['day_of_month'] and ((d.year-start.year)*12+d.month-start.month)%interval==0


def occurrences_on_day(rule, day, timezone_name):
    """Return known event instants in the requested local calendar day."""
    day=date.fromisoformat(day) if isinstance(day,str) else day
    if not rule or not rule.get('local_time'): return []
    target=ZoneInfo(timezone_name)
    if rule['frequency'] is None:
        point=datetime.fromisoformat(rule['start_at_utc']).astimezone(target)
        return [point.isoformat()] if point.date()==day else []
    origin=ZoneInfo(rule['timezone']); results=[]
    for delta in range(-2,3):
        source_day=day+timedelta(days=delta)
        if not _matches_source_day(rule,source_day): continue
        wall=datetime.combine(source_day,time.fromisoformat(rule['local_time']))
        point=wall.replace(tzinfo=origin)
        # Do not invent an instant for an ambiguous or nonexistent DST occurrence.
        if (point.astimezone(timezone.utc).astimezone(origin).replace(tzinfo=None)!=wall
                or point.utcoffset()!=wall.replace(tzinfo=origin,fold=1).utcoffset()):
            continue
        converted=point.astimezone(target)
        if converted.date()==day: results.append(converted.isoformat())
    return sorted(set(results))


def matches_day(rule, day, timezone_name=None):
    if not rule: return False
    day=date.fromisoformat(day) if isinstance(day,str) else day
    rule=normalize_rule(rule)
    if not rule['local_time']:
        return _matches_source_day(rule,day)
    return bool(occurrences_on_day(rule,day,timezone_name or rule['timezone']))


def event_local(rule, timezone_name='Asia/Taipei', query_day=None):
    """Presentation only. Never feed converted fields back into persistence."""
    if not rule: return None
    r=normalize_rule(rule)
    zone=ZoneInfo(timezone_name)
    result=dict(r)
    result['local_start_at']=datetime.fromisoformat(r['start_at_utc']).astimezone(zone).isoformat()
    result['local_end_at']=datetime.fromisoformat(r['end_at_utc']).astimezone(zone).isoformat() if r['end_at_utc'] else None
    result['display_timezone']=timezone_name
    result['precision']='datetime' if r['local_time'] else 'date'
    result['time_note']='週期以原始 timezone、weekdays_json、local_time 為準；local_start_at 僅為規則起點，非每次發生時刻。' if r['frequency'] else ('僅知來源當地日期；UTC 區間邊界不是事件實際時刻。' if not r['local_time'] else 'local_start_at 是使用者時區的實際事件時刻。')
    if r['frequency'] is None and r['local_time']:
        result['display_date']=result['local_start_at'][:10]
    else:
        result['display_date']=r['start_date']
    if query_day is not None and r['local_time']:
        result['occurrences_on_query_date']=occurrences_on_day(r,query_day,timezone_name)
        result['query_date']=str(query_day)
    return result


def memory_local(memory, timezone_name='Asia/Taipei', query_day=None):
    return dict(memory,event_time=event_local(memory.get('event_time'),timezone_name,query_day))


def source_rule(rule, timezone_name):
    if rule is None: return None
    return normalize_rule(dict({k:v for k,v in rule.items() if k not in ('start_at_utc','end_at_utc')},timezone=timezone_name))
