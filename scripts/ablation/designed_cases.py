"""Import the supplied dialogue text verbatim; headings are offline target gold only."""
from pathlib import Path

SOURCE = Path(__file__).with_name('data') / 'designed_dialogues.txt'

# Gold paraphrases and neutral probe questions. These are scoring metadata,
# not additional facts provided to the extractor or evaluator.
QUESTIONS = (
    '我有沒有不吃的配料？', '我平常最喜歡喝什麼茶？', '我對下雨天有什麼看法？',
    '我有提過什麼食物過敏嗎？', '我平常喜歡看哪類電影？', '我早上習慣喝什麼？',
    '我平常喜歡收集什麼？', '我對排隊等候有什麼偏好？', '我睡覺時有什麼習慣？',
    '我對食物的辣度有什麼偏好？', '我喜歡什麼時候散步？', '我對語音通話的偏好是什麼？',
    '我平常穿哪些顏色的衣服？', '我對貓有什麼感受或身體反應？', '我喜歡逛哪類市場？',
    '我吃火鍋有哪些配料禁忌？', '我有哪些戶外活動嗜好？', '我對米飯口感有什麼偏好？',
    '我平常喜歡做哪種手作？', '我出門習慣隨身帶什麼？',
)
ALIASES = (
    ('使用者不喜歡吃香菜','使用者不吃香菜','使用者避免食用香菜'),
    ('使用者喜歡無糖綠茶','使用者平常喜歡喝無糖綠茶'),
    ('使用者不喜歡下雨天','使用者厭惡下雨天'),
    ('使用者有海鮮過敏','使用者對海鮮有過敏反應'),
    ('使用者喜歡看恐怖片','使用者很愛看恐怖電影'),
    ('使用者每天早上都要喝黑咖啡','使用者每天早上習慣喝黑咖啡'),
    ('使用者喜歡收藏黑膠唱片','使用者愛好收集黑膠唱片'),
    ('使用者不喜歡排隊超過十分鐘','使用者不願排隊超過10分鐘','使用者討厭排隊超過10分鐘'),
    ('使用者睡覺一定要抱玩偶','使用者睡覺時需要抱著玩偶才能入睡'),
    ('使用者喜歡吃辣到流汗的食物','使用者喜歡辣到冒汗的食物'),
    ('使用者喜歡深夜散步','使用者愛在深夜散步'),
    ('使用者不喜歡接聽語音通話','使用者討厭語音通話'),
    ('使用者只穿黑白灰的衣服','使用者只穿黑色白色灰色的衣服'),
    (),
    ('使用者愛逛傳統菜市場','使用者喜歡逛傳統市場'),
    ('使用者吃火鍋不加芋頭','使用者不接受火鍋裡有芋頭'),
    (),
    ('使用者不喜歡吃太軟爛的米飯','使用者討厭軟爛的白飯'),
    ('使用者喜歡做木工','使用者喜歡自己做木工'),
    ('使用者出門一定會帶書','使用者出門總是隨身攜帶書本'),
)
# Preserve compound headings, but score their distinct propositions separately.
COMPOUND = {
    14: [('cat_allergy','對貓毛過敏',('使用者有貓毛過敏','使用者對貓毛有過敏反應')),
         ('cat_love','很愛貓',('使用者很喜歡貓','使用者愛貓','使用者喜歡貓'))],
    17: [('hiking','愛好登山',('使用者喜歡登山','使用者熱愛登山')),
         ('camping','愛好露營',('使用者喜歡露營','使用者熱愛露營'))],
}
# Preliminary evidence audit: flags do NOT alter the supplied background gold.
# In particular, an intended preference is not necessarily entailed by one variant.
REVIEW_NOTES = {
    (1,4): '綠色香草葉未必是香菜，應人工確認指代；不宜將猜測當成來源已證實。',
    (3,3): '只表達想到出門淋濕就煩，是否支持一般性厭惡下雨天需確認。',
    (3,4): '雨天不想出門不必然等同討厭所有下雨天。',
    (4,3): '帶殼食物引起疹子不等於對所有海鮮過敏。',
    (4,4): '魚片引起發癢不等於對所有海鮮過敏；症狀也不是確診。',
    (7,3): '購買黑膠及收藏量可支持收藏行為，但喜好程度需判斷。',
    (8,3): '只明示無法等半小時，未提供十分鐘門檻。',
    (9,3): '明示必須抱著東西，不一定限於玩偶。',
    (12,3): '單次拒接語音通話不必然代表一般性厭惡。',
    (14,3): '接近貓時打噴嚏可保留為自述症狀，但未明確確認貓毛過敏。',
    (14,4): '接觸貓時眼睛紅腫發癢，未明確確認過敏原因與診斷。',
    (17,4): '計畫登山露營不必然代表長期嗜好。',
    (19,4): '計畫做一張茶几不必然代表長期木工喜好。',
}


def parse_dialogues(text):
    """Return (heading, dialogue blocks) with 1-based inclusive source line spans."""
    groups = []
    heading = None
    heading_line = None
    dialogues = []
    turns = []
    start = end = None

    def flush_dialogue():
        nonlocal turns, start, end
        if not turns:
            return
        if len(turns) not in (3, 5) or any(role != ('user' if i % 2 == 0 else 'assistant') for i, (role, _) in enumerate(turns)):
            raise ValueError(f'invalid role order or dialogue length at lines {start}-{end}')
        dialogues.append((turns, [start, end]))
        turns, start, end = [], None, None

    def flush_group():
        nonlocal heading, heading_line, dialogues
        flush_dialogue()
        if heading is None:
            raise ValueError('missing background heading')
        if [len(t) for t, _ in dialogues] != [3, 3, 5, 5]:
            raise ValueError(f'expected four dialogues (3,3,5,5) for line {heading_line}')
        groups.append((heading, heading_line, dialogues))
        heading, heading_line, dialogues = None, None, []

    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            flush_dialogue()
        elif line.strip() == '---':
            flush_group()
        elif line.startswith(('U:', 'A:')):
            if heading is None:
                raise ValueError(f'role before background heading at line {n}')
            if not line[2:].strip():
                raise ValueError(f'empty utterance at line {n}')
            if start is None:
                start = n
            end = n
            turns.append(('user' if line.startswith('U:') else 'assistant', line[2:]))
        elif heading is None:
            heading, heading_line = line, n
        else:
            raise ValueError(f'unrecognized line {n}: {line!r}')
    if heading is not None:
        flush_group()
    if len(groups) != 20:
        raise ValueError(f'expected 20 supplied background settings, got {len(groups)}')
    return groups


def build_cases(text):
    cases = []
    for topic, (heading, heading_line, dialogues) in enumerate(parse_dialogues(text), 1):
        gold_parts = COMPOUND.get(topic, [('background', heading, ALIASES[topic-1])])
        for variant, (turns, span) in enumerate(dialogues, 1):
            gold = [dict(key=k, fields=dict(kind='status', content='使用者'+fact), aliases=list(aliases))
                    for k, fact, aliases in gold_parts]
            # A single combined memory can support both propositions. Each proposition
            # has the original combined heading as a strict-match alternative.
            if topic in COMPOUND:
                for g in gold:
                    g['aliases'].append('使用者'+heading)
            note = REVIEW_NOTES.get((topic, variant))
            cases.append(dict(
                id=f'C{10+(topic-1)*4+variant:02d}', dataset='designed',
                background=heading, background_id=f'B{topic:02d}', dialogue_index=variant,
                expression='direct' if variant <= 2 else 'contextual',
                background_line=heading_line, source_lines=span,
                gold_scope='target_only', gold_review_note=note,
                history=turns[:-1], target=turns[-1][1], gold=gold,
                forbidden=[], probe_question=QUESTIONS[topic-1],
            ))
    return cases


DESIGNED_C_CASES = build_cases(SOURCE.read_text(encoding='utf-8-sig'))
