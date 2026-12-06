"""Canonical event rules; calendar dates are local, end_date is exclusive."""
from datetime import date
from zoneinfo import ZoneInfo
from .models import MemoryValidationError

def normalize_rule(rule):
    try:
        allowed={'frequency','interval_value','weekdays_json','day_of_month','start_date','end_date','timezone'}
        if not isinstance(rule,dict) or set(rule)-allowed: raise ValueError()
        start=date.fromisoformat(rule['start_date']); end=date.fromisoformat(rule['end_date']) if rule.get('end_date') else None
        frequency=rule.get('frequency'); interval=rule.get('interval_value',1)
        weekdays=rule.get('weekdays_json'); dom=rule.get('day_of_month'); tz=rule.get('timezone','Asia/Taipei')
        ZoneInfo(tz)
        if end and end<=start or type(interval) is not int or interval<1: raise ValueError()
        if frequency is None:
            if weekdays is not None or dom is not None or interval!=1 or end is not None: raise ValueError()
        elif frequency=='WEEKLY':
            if not isinstance(weekdays,list) or not weekdays or any(type(d) is not int or not 1<=d<=7 for d in weekdays) or dom is not None: raise ValueError()
            weekdays=sorted(set(weekdays))
        elif frequency=='MONTHLY':
            if type(dom) is not int or not 1<=dom<=31 or weekdays is not None: raise ValueError()
        else: raise ValueError()
        return dict(frequency=frequency,interval_value=interval,weekdays_json=weekdays,day_of_month=dom,start_date=start.isoformat(),end_date=end.isoformat() if end else None,timezone=tz)
    except (ValueError,TypeError,KeyError) as exc:
        raise MemoryValidationError('event_time 日期或週期規則不正確。') from exc

def validate_fields(fields):
    if not isinstance(fields,dict) or set(fields)-{'content','kind','event_time'} or not isinstance(fields.get('content'),str) or not fields['content'].strip() or fields.get('kind') not in ('event','status'):
        raise MemoryValidationError('記憶必須包含 content、kind。')
    rule=fields.get('event_time')
    if fields['kind']=='status' and rule is not None: raise MemoryValidationError('status 不得有 event_time。')
    if fields['kind']=='event': rule=normalize_rule(rule)
    return dict(content=fields['content'].strip(),kind=fields['kind'],event_time=rule)

def matches_day(rule,day):
    if not rule: return False
    d=date.fromisoformat(day) if isinstance(day,str) else day
    start=date.fromisoformat(rule['start_date']); end=date.fromisoformat(rule['end_date']) if rule.get('end_date') else None
    if d<start or end and d>=end: return False
    f=rule['frequency']; interval=rule['interval_value']
    if f is None: return d==start
    if f=='WEEKLY': return d.isoweekday() in rule['weekdays_json'] and ((d-start).days+start.weekday())//7 % interval==0
    return d.day==rule['day_of_month'] and ((d.year-start.year)*12+d.month-start.month)%interval==0
