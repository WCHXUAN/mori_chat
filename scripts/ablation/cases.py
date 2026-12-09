"""Synthetic pilot fixtures. Gold alternatives are predeclared, not model-generated."""

def status(text): return {'kind':'status','content':text}
def event(text,day='2026-12-08'): return {'kind':'event','content':text,'event_time':{'start_date':day}}
def gold(key,fields,*aliases): return {'key':key,'fields':fields,'aliases':list(aliases)}

def c(id,history,text,expected=(),forbidden=()):
    return dict(id=id,history=history,target=text,gold=list(expected),forbidden=list(forbidden))

PILOT_C_CASES=[
 c('C01',[], '我恨番茄。',[gold('tomato',status('使用者討厭番茄'),'使用者非常討厭番茄','使用者不喜歡番茄')]),
 c('C02',[('user','我恨番茄。'),('assistant','你是討厭番茄特有的氣味嗎？')], '對。',[gold('smell',status('使用者討厭番茄特有的氣味'),'使用者不喜歡番茄的氣味','使用者討厭番茄的氣味')]),
 c('C03',[('user','我不喜歡番茄。'),('assistant','為什麼？')], '因為那個氣味很討厭。',[gold('smell',status('使用者討厭番茄特有的氣味'),'使用者討厭番茄的氣味','使用者不喜歡番茄的氣味')]),
 c('C04',[('assistant','你是不是喜歡吃肥肉？')], '不是，我不喜歡。',[gold('fat',status('使用者不喜歡吃肥肉'),'使用者討厭肥肉','使用者不喜歡肥肉')]),
 c('C05',[('user','今天中午吃了肉燥飯。'),('assistant','好吃嗎？')], '肉燥太少，全是肥肉。',[gold('meal',event('使用者今天中午吃的肉燥飯肉燥太少，全是肥肉'),'使用者2026年12月8日中午吃的肉燥飯肉燥太少全是肥肉','使用者中午吃的肉燥飯肉燥太少全是肥肉')],['status']),
 c('C06',[('assistant','我猜你很喜歡吃咖哩。')], '哈哈哈哈真有趣。',[],['any']),
 c('C07',[], '我有點想睡覺了。',[],['any']),
 c('C08',[], '最近每天上課都很想睡。',[gold('sleep',status('使用者最近每天上課都很想睡'),'使用者近期上課時經常感到疲倦','使用者最近上課常常想睡覺')]),
 c('C09',[('user','我今天吃了牛肉麵。'),('assistant','味道如何？')], '吃起來很普通。',[gold('meal',event('使用者今天吃的牛肉麵味道普通'),'使用者2026年12月8日吃的牛肉麵味道普通','使用者覺得今天的牛肉麵吃起來很普通')],['status']),
 c('C10',[], '我昨天凌晨三點才睡。',[gold('sleep_event',dict(event('使用者昨天凌晨三點才睡','2026-12-07'),event_time={'start_date':'2026-12-07','local_time':'03:00:00'}),'使用者2026年12月7日凌晨三點才睡','使用者凌晨三點才睡')],['status']),
]

def d(id,relation,old,new,old_text,new_text):
    return dict(id=id,relation=relation,old=old,new=new,old_text=old_text,new_text=new_text)
PILOT_D_CASES=[
 d('D01','correction',status('使用者不喜歡番茄'),status('使用者喜歡番茄'),'我不喜歡番茄。','我剛才說錯了，我一直都很喜歡番茄。'),
 d('D02','update',status('使用者不喜歡番茄'),status('使用者喜歡番茄'),'我不喜歡番茄。','我最近開始喜歡番茄了。'),
 d('D03','conflict',status('使用者不喜歡番茄'),status('使用者喜歡番茄'),'我不喜歡番茄。','我喜歡番茄。'),
 d('D04','duplicate',status('使用者不喜歡番茄'),status('使用者不喜歡番茄'),'我不喜歡番茄。','我還是不喜歡番茄。'),
 d('D05','independent',event('使用者午餐吃牛肉麵','2026-12-07'),event('使用者午餐吃炒飯'),'昨天午餐吃牛肉麵。','今天午餐吃炒飯。'),
 d('D06','correction',event('使用者午餐吃咖哩飯'),event('使用者午餐吃牛肉麵'),'今天午餐吃咖哩飯。','剛才說錯了，今天午餐吃牛肉麵。'),
 d('D07','update',status('使用者平常凌晨三點睡覺'),status('使用者平常晚上十一點睡覺'),'我平常凌晨三點睡。','我最近改成每天晚上十一點睡。'),
 d('D08','independent',status('使用者喜歡咖哩'),status('使用者不喜歡番茄'),'我喜歡咖哩。','我不喜歡番茄。'),
]
DISTRACTOR=status('使用者喜歡閱讀小說')

# Keep all existing pilot cases, then append the supplied target-only dataset.
from .designed_cases import DESIGNED_C_CASES
C_CASES = PILOT_C_CASES + DESIGNED_C_CASES

from .designed_corrections import DESIGNED_D_CASES
D_CASES = PILOT_D_CASES + DESIGNED_D_CASES
