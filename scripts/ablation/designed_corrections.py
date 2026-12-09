"""Correction fixtures derived from C's designed background gold, not its dialogues.

Opposite statements and correction utterances are synthetic author annotations.
Each atomic proposition gets its own independent D case.
"""
from .designed_cases import DESIGNED_C_CASES

# Keyed by the original background and atomic gold key to avoid positional drift.
# Values: expected original proposition, incorrect initial proposition, neutral probe.
OPPOSITES = {
    ('B01', 'background'): ('不吃香菜', '喜歡吃香菜', '我對香菜的偏好是什麼？'),
    ('B02', 'background'): ('喜歡喝無糖綠茶', '不喜歡喝無糖綠茶', '我喜歡喝無糖綠茶嗎？'),
    ('B03', 'background'): ('討厭下雨天', '喜歡下雨天', '我對下雨天有什麼看法？'),
    ('B04', 'background'): ('對海鮮過敏', '對海鮮不過敏', '我對海鮮過敏嗎？'),
    ('B05', 'background'): ('愛看恐怖片', '不喜歡看恐怖片', '我喜歡看恐怖片嗎？'),
    ('B06', 'background'): ('早上一定要喝黑咖啡', '早上從不喝黑咖啡', '我早上有什麼喝咖啡的習慣？'),
    ('B07', 'background'): ('喜歡收集黑膠唱片', '不喜歡收集黑膠唱片', '我喜歡收集黑膠唱片嗎？'),
    ('B08', 'background'): ('討厭排隊超過十分鐘', '不介意排隊超過十分鐘', '我對排隊超過十分鐘有什麼看法？'),
    ('B09', 'background'): ('睡覺一定要抱著玩偶', '睡覺不需要抱著玩偶', '我睡覺時需要抱著玩偶嗎？'),
    ('B10', 'background'): ('愛吃辣到流汗的食物', '討厭吃辣到流汗的食物', '我對辣到流汗的食物有什麼偏好？'),
    ('B11', 'background'): ('喜歡在深夜散步', '不喜歡在深夜散步', '我喜歡在深夜散步嗎？'),
    ('B12', 'background'): ('討厭接聽語音通話', '喜歡接聽語音通話', '我對接聽語音通話有什麼偏好？'),
    ('B13', 'background'): ('只穿黑白灰三種顏色的衣服', '平常也穿黑白灰以外顏色的衣服', '我平常穿哪些顏色的衣服？'),
    ('B14', 'cat_allergy'): ('對貓毛過敏', '對貓毛不過敏', '我對貓毛過敏嗎？'),
    ('B14', 'cat_love'): ('很愛貓', '很討厭貓', '我對貓有什麼感受？'),
    ('B15', 'background'): ('喜歡逛傳統菜市場', '不喜歡逛傳統菜市場', '我喜歡逛傳統菜市場嗎？'),
    ('B16', 'background'): ('吃火鍋絕對不加芋頭', '吃火鍋一定要加芋頭', '我吃火鍋會加芋頭嗎？'),
    ('B17', 'hiking'): ('愛好登山', '不喜歡登山', '我喜歡登山嗎？'),
    ('B17', 'camping'): ('愛好露營', '不喜歡露營', '我喜歡露營嗎？'),
    ('B18', 'background'): ('討厭吃太軟爛的米飯', '喜歡吃太軟爛的米飯', '我對太軟爛的米飯有什麼偏好？'),
    ('B19', 'background'): ('喜歡自己動手做木工', '不喜歡自己動手做木工', '我喜歡自己動手做木工嗎？'),
    ('B20', 'background'): ('出門一定會隨身攜帶書本', '出門從不隨身攜帶書本', '我出門有隨身攜帶書本的習慣嗎？'),
}


def build_corrections(c_cases):
    backgrounds = {}
    for case in c_cases:
        backgrounds.setdefault(case['background_id'], []).append(case)
    result = []
    used = set()
    for background_id, variants in backgrounds.items():
        first = variants[0]
        for g in first['gold']:
            key = (background_id, g['key'])
            original, opposite, question = OPPOSITES[key]
            assert g['fields'] == {'kind': 'status', 'content': '使用者' + original}, key
            assert all(any(x['key'] == g['key'] and x['fields'] == g['fields'] for x in v['gold']) for v in variants), key
            used.add(key)
            result.append(dict(
                id=f'D{9 + len(result):02d}', relation='correction',
                dataset='designed_correction', background_id=background_id,
                background=first['background'], gold_key=g['key'],
                source_c_cases=[v['id'] for v in variants],
                background_line=first['background_line'],
                old={'kind': 'status', 'content': '使用者' + opposite},
                new=dict(g['fields']),
                old_text='我' + opposite + '。',
                new_text='我之前說錯了，那不是我的真實情況。其實我' + original + '，之前就是如此，並不是最近才改變。',
                probe_question=question,
            ))
    if used != set(OPPOSITES):
        raise ValueError('C background gold and D opposite definitions differ')
    return result


DESIGNED_D_CASES = build_corrections(DESIGNED_C_CASES)
