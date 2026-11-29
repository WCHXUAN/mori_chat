/* 展示模式使用虛構資料與本機回放。 */
// =========================================================================
// DATA MODEL & HYBRID RETRIEVAL ENGINE
// =========================================================================

function createInitialState(scenarioKey) {
  if (scenarioKey === 'exhibition') {
    return {
      scenarioKey: 'exhibition',
      title: '週末看展與海邊散步',
      sessionsLoaded: 2,
      queryDate: '2026-04-05',
      conversations: [
        { id: 'S01', started_at: '2026-04-01 10:00:00' },
        { id: 'S02', started_at: '2026-04-02 15:20:00' }
      ],
      messages: [
        { id: 'U01', session_id: 'S01', role: 'user', text: '我最近好想出去玩，跟小安約好 4 月 10 日要一起去看當代藝術展', sent_at: '4月1日 10:01' },
        { id: 'A01', session_id: 'S01', role: 'assistant', text: '想出去走走很不錯啊！你們決定好 4 月 10 日那天要在哪裡集合了嗎？', sent_at: '4月1日 10:01' },
        { id: 'U07', session_id: 'S02', role: 'user', text: '看展那天我們約在展館入口集合！不過門票票價我還要再查一下是多少錢', sent_at: '今天 15:20' },
        { id: 'A02', session_id: 'S02', role: 'assistant', text: '好呀，已經幫你記在 4 月 10 日的筆記裡了，門票票價等你查到再跟我說！', sent_at: '今天 15:20' }
      ],
      session3Messages: [
        { id: 'U13', session_id: 'S03', role: 'user', text: '看完展我們傍晚還想順便去附近的海邊放空散步，不想跑太遠', sent_at: '今天 20:10' },
        { id: 'A03', session_id: 'S03', role: 'assistant', text: '聽起來是很舒服的半日行程！已經幫你把傍晚去海邊散步也接續寫進 4 月 10 日那天的筆記裡囉。', sent_at: '今天 20:10' }
      ],
      memories: [
        {
          id: 'M01_v1', logical_id: 'L_EXH_DATE', version: 1, category: 'event', topic_id: '近期約定',
          subject_id: '我與小安', event_id: 'E_EXH', relation: '看當代藝術展日期', value: '4 月 10 日',
          modality: '已確定', status: 'current', valid_from: '2026-04-01', valid_to: null, recorded_at: '4月1日 10:01'
        },
        {
          id: 'M02_v1', logical_id: 'L_EXH_COMP', version: 1, category: 'profile', topic_id: '人際關係',
          subject_id: '小安', event_id: 'E_EXH', relation: '常一起看展與出遊的好友', value: '小安（看展與週末出遊夥伴）',
          modality: '長期關係', status: 'current', valid_from: '2026-04-01', valid_to: null, recorded_at: '4月1日 10:01'
        },
        {
          id: 'M03_v1', logical_id: 'L_EXH_LOC', version: 1, category: 'profile', topic_id: '出遊偏好',
          subject_id: '我', event_id: 'E_EXH', relation: '休閒放鬆偏好', value: '喜歡看藝術展、去海邊放空且不想跑太遠',
          modality: '長期偏好', status: 'current', valid_from: '2026-04-02', valid_to: null, recorded_at: '今天 15:20'
        },
        {
          id: 'M04_v1', logical_id: 'L_EXH_PRICE', version: 1, category: 'event', topic_id: '待確認事項',
          subject_id: '當代藝術展', event_id: 'E_EXH', relation: '門票票價', value: '待確認（尚未查明金額）',
          modality: '待確認', status: 'current', valid_from: '2026-04-02', valid_to: null, recorded_at: '今天 15:20'
        }
      ],
      memory_sources: [
        { memory_id: 'M01_v1', message_id: 'U01' },
        { memory_id: 'M02_v1', message_id: 'U01' },
        { memory_id: 'M03_v1', message_id: 'U07' },
        { memory_id: 'M04_v1', message_id: 'U07' }
      ],
      notes: [
        { note_id: 'N01', event_date: '2026-04-10', display_date: '4月10日', weekday: '週五', day_num: 10, topic_id: '週末出遊', title: '和小安去看當代藝術展' },
        { note_id: 'N02', event_date: '2026-04-09', display_date: '4月9日', weekday: '週四', day_num: 9, topic_id: '行前準備', title: '看展前一晚的行前準備' }
      ],
      note_claims: [
        { claim_id: 'C01', note_id: 'N01', paragraph_no: 1, sentence_no: 1, sentence: '約好 4 月 10 日和小安一起去看當代藝術展，當天在展館入口集合。', version: 1 },
        { claim_id: 'C02', note_id: 'N01', paragraph_no: 1, sentence_no: 2, sentence: '展覽的門票票價還要再查一下是多少錢。', version: 1 },
        { claim_id: 'C03', note_id: 'N02', paragraph_no: 1, sentence_no: 1, sentence: '為了準備 4 月 10 日和小安去看當代藝術展，記得先充好相機電池並確認交通路線。', version: 1 }
      ],
      claim_refs: [
        { claim_id: 'C01', memory_id: 'M01_v1' },
        { claim_id: 'C01', memory_id: 'M02_v1' },
        { claim_id: 'C01', memory_id: 'M03_v1' },
        { claim_id: 'C02', memory_id: 'M04_v1' },
        { claim_id: 'C03', memory_id: 'M01_v1' },
        { claim_id: 'C03', memory_id: 'M02_v1' }
      ],
      revisions: [],
      memory_recurrences: [],
      quickQuestions: [
        { label: '問目前看展是哪天？', text: '我們看展現在是約哪一天？在哪裡集合？', mode: 'current' },
        { label: '問原本一開始約哪天？', text: '我們原本一開始約好哪一天去看展？', mode: 'original' },
        { label: '問看展同行者是誰？', text: '這次一起去看展的同行者是誰？', mode: 'current' },
        { label: '問展覽門票多少錢？', text: '當代藝術展的門票票價是多少錢？', mode: 'current' }
      ],
      presetCorrections: [
        {
          label: '改期到 4 月 12 日',
          claimId: 'C01',
          text: '因為週末臨時有事，4 月 4 日決定把看展日期改為 4 月 12 日，同行者跟集合地點不變。',
          validFrom: '2026-04-04'
        },
        {
          label: '只把句子寫簡短一點',
          claimId: 'C01',
          text: '幫我把句子寫簡短一點就好，日期 4 月 10 日、小安與展館入口都沒錯。',
          validFrom: '2026-04-01'
        }
      ]
    };
  }

  if (scenarioKey === 'coffee') {
    return {
      scenarioKey: 'coffee',
      title: '朋友與個人飲料偏好',
      sessionsLoaded: 2,
      queryDate: '2026-04-05',
      conversations: [
        { id: 'S01', started_at: '2026-04-01 09:00:00' },
        { id: 'S02', started_at: '2026-04-02 14:00:00' }
      ],
      messages: [
        { id: 'U01', session_id: 'S01', role: 'user', text: '每次聚會小安都固定喝美式咖啡，我今天下午陪他去買咖啡，我自己其實都喝無糖烏龍茶', sent_at: '4月1日 09:02' },
        { id: 'A01', session_id: 'S01', role: 'assistant', text: '原來如此！已經幫你記下飲料偏好了，下次聚會點飲料時就不怕忘記囉。', sent_at: '4月1日 09:02' },
        { id: 'U05', session_id: 'S02', role: 'user', text: '4 月 11 日部門聚餐我們要順便幫大家訂飲料，另外我 4 月 10 日要去看展', sent_at: '4月2日 14:05' },
        { id: 'A02', session_id: 'S02', role: 'assistant', text: '好呀，我把 4 月 11 日聚會訂飲料跟 4 月 10 日看展都記進日曆筆記裡了！', sent_at: '4月2日 14:05' }
      ],
      session3Messages: [
        { id: 'U09', session_id: 'S03', role: 'user', text: '幫我確認一下飲食筆記跟聚會安排寫得對不對', sent_at: '4月3日 16:00' },
        { id: 'A03', session_id: 'S03', role: 'assistant', text: '你可以點底下的「筆記」或「我的」切過去看看，如果有記錯的地方直接反白按右鍵就能告訴我！', sent_at: '4月3日 16:00' }
      ],
      memories: [
        {
          id: 'M07_v1', logical_id: 'L_COFFEE_PREF', version: 1, category: 'profile', topic_id: '飲食喜好',
          subject_id: '我 (系統誤記)', event_id: 'E_DRINK', relation: '日常咖啡習慣', value: '習慣喝美式咖啡',
          modality: '長期偏好', status: 'current', valid_from: '2026-04-01', valid_to: null, recorded_at: '4月1日 09:02'
        },
        {
          id: 'M08_v1', logical_id: 'L_TEA_PREF', version: 1, category: 'profile', topic_id: '飲食喜好',
          subject_id: '我', event_id: 'E_DRINK', relation: '平常喝的茶飲', value: '固定喝無糖烏龍茶',
          modality: '長期偏好', status: 'current', valid_from: '2026-04-01', valid_to: null, recorded_at: '4月1日 09:02'
        },
        {
          id: 'M09_v1', logical_id: 'L_EXH_DATE2', version: 1, category: 'event', topic_id: '近期約定',
          subject_id: '我', event_id: 'E_EXH2', relation: '看展日期', value: '4 月 10 日',
          modality: '已確定', status: 'current', valid_from: '2026-04-02', valid_to: null, recorded_at: '4月2日 14:05'
        }
      ],
      memory_sources: [
        { memory_id: 'M07_v1', message_id: 'U01' },
        { memory_id: 'M08_v1', message_id: 'U01' },
        { memory_id: 'M09_v1', message_id: 'U05' }
      ],
      notes: [
        { note_id: 'N11', event_date: '2026-04-01', display_date: '4月1日', weekday: '週三', day_num: 1, topic_id: '日常紀錄', title: '下午陪小安去買咖啡' },
        { note_id: 'N12', event_date: '2026-04-11', display_date: '4月11日', weekday: '週六', day_num: 11, topic_id: '聚餐備忘', title: '部門聚餐飲料清單與看展行程' }
      ],
      note_claims: [
        { claim_id: 'C11', note_id: 'N11', paragraph_no: 1, sentence_no: 1, sentence: '日常喜歡喝美式咖啡，平時也會點無糖烏龍茶。', version: 1 },
        { claim_id: 'C18', note_id: 'N12', paragraph_no: 1, sentence_no: 1, sentence: '聚餐時記得替自己點一杯美式咖啡。', version: 1 },
        { claim_id: 'C21', note_id: 'N12', paragraph_no: 1, sentence_no: 2, sentence: '另外前一天 4 月 10 日已經排好要去看展。', version: 1 }
      ],
      claim_refs: [
        { claim_id: 'C11', memory_id: 'M07_v1' },
        { claim_id: 'C11', memory_id: 'M08_v1' },
        { claim_id: 'C18', memory_id: 'M07_v1' },
        { claim_id: 'C21', memory_id: 'M09_v1' }
      ],
      revisions: [],
      memory_recurrences: [],
      quickQuestions: [
        { label: '問誰喜歡喝美式咖啡？', text: '請問喜歡喝美式咖啡的是誰？我自己喜歡喝什麼？', mode: 'current' },
        { label: '問我以前喜歡喝咖啡嗎？', text: '我以前在 4 月 1 日的時候喜歡喝美式咖啡嗎？', mode: 'original' },
        { label: '問聚會要幫誰點咖啡？', text: '聚會訂飲料的時候，美式咖啡是要幫誰點的？', mode: 'current' },
        { label: '問看展是哪一天？', text: '請問我看展的日期是哪一天？', mode: 'current' }
      ],
      presetCorrections: [
        {
          label: '更正為小安喜歡喝咖啡（理解錯誤）',
          claimId: 'C11',
          text: '你記錯人了！當時原話是說小安固定喝美式咖啡，我只是陪他去買，我自己都喝無糖烏龍茶。',
          validFrom: '2026-04-01'
        }
      ]
    };
  }

  return {
    scenarioKey: 'course',
    title: '每週三人工智慧課程',
    sessionsLoaded: 2,
    queryDate: '2026-04-15',
    conversations: [
      { id: 'S01', started_at: '2026-04-01 08:30:00' },
      { id: 'S02', started_at: '2026-04-03 18:00:00' }
    ],
    messages: [
      { id: 'U01', session_id: 'S01', role: 'user', text: '這學期從 4 月 1 日開始，我每週三下午兩點都會去理工大樓上人工智慧課程', sent_at: '4月1日 08:31' },
      { id: 'A01', session_id: 'S01', role: 'assistant', text: '好的，已經幫你記下每週三下午兩點的人工智慧課囉！', sent_at: '4月1日 08:31' },
      { id: 'U04', session_id: 'S02', role: 'user', text: '人工智慧課我們這組是跟小安同組做期中專題，教室在理工大樓 B204', sent_at: '4月3日 18:02' },
      { id: 'A02', session_id: 'S02', role: 'assistant', text: '收到！已把同組夥伴小安跟教室 B204 補充進課表筆記了。', sent_at: '4月3日 18:02' }
    ],
    session3Messages: [
      { id: 'U08', session_id: 'S03', role: 'user', text: '幫我整理一下目前的每週固定課表與專題筆記', sent_at: '4月8日 20:00' },
      { id: 'A03', session_id: 'S03', role: 'assistant', text: '已經幫你整理好囉！可以點下方「筆記」查看。', sent_at: '4月8日 20:00' }
    ],
    memories: [
      {
        id: 'M21_v1', logical_id: 'L_AI_CLASS', version: 1, category: 'profile', topic_id: '每週固定作息',
        subject_id: '我', event_id: 'E_AICLASS', relation: '每週固定課程', value: '每週三下午 14:00 人工智慧課',
        modality: '每週重複', status: 'current', valid_from: '2026-04-01', valid_to: null, recorded_at: '4月1日 08:31'
      },
      {
        id: 'M22_v1', logical_id: 'L_AI_ROOM', version: 1, category: 'profile', topic_id: '人際與常去地點',
        subject_id: '我與小安', event_id: 'E_AICLASS', relation: '上課教室與專題夥伴', value: '理工大樓 B204（與小安同組）',
        modality: '長期資訊', status: 'current', valid_from: '2026-04-03', valid_to: null, recorded_at: '4月3日 18:02'
      }
    ],
    memory_sources: [
      { memory_id: 'M21_v1', message_id: 'U01' },
      { memory_id: 'M22_v1', message_id: 'U04' }
    ],
    notes: [
      { note_id: 'N21', event_date: '2026-04-08', display_date: '4月8日', weekday: '週三', day_num: 8, topic_id: '課堂紀錄', title: '下午去理工大樓 B204 上人工智慧課' },
      { note_id: 'N22', event_date: '2026-04-15', display_date: '4月15日', weekday: '週三', day_num: 15, topic_id: '專題討論', title: '和小安討論人工智慧期中專題' }
    ],
    note_claims: [
      { claim_id: 'C31', note_id: 'N21', paragraph_no: 1, sentence_no: 1, sentence: '這學期每週三下午兩點固定到理工大樓 B204 上人工智慧課程。', version: 1 },
      { claim_id: 'C32', note_id: 'N22', paragraph_no: 1, sentence_no: 1, sentence: '每週三下午的人工智慧課和同組的小安一起留下來討論期中專題。', version: 1 }
    ],
    claim_refs: [
      { claim_id: 'C31', memory_id: 'M21_v1' },
      { claim_id: 'C31', memory_id: 'M22_v1' },
      { claim_id: 'C32', memory_id: 'M21_v1' },
      { claim_id: 'C32', memory_id: 'M22_v1' }
    ],
    revisions: [],
    memory_recurrences: [
      {
        id: 'REC_01', memory_id: 'M21_v1', frequency: 'WEEKLY', interval_value: 1,
        weekdays_json: '["WED"]', day_of_month: null, start_date: '2026-04-01', end_date: null, timezone: 'Asia/Taipei'
      }
    ],
    quickQuestions: [
      { label: '問現在人工智慧是週幾？', text: '請問現在人工智慧課程是每週幾上課？教室在哪裡？', mode: 'current' },
      { label: '問 4/8 (週三) 那天有課嗎？', text: '請問 2026-04-08 星期三那天下午我有人工智慧課嗎？', mode: 'at_date', dateOverride: '2026-04-08' },
      { label: '問調課前原本是週幾？', text: '人工智慧課程在調課之前，原本是每週幾上課？', mode: 'original' },
      { label: '問專題同組隊友是誰？', text: '我人工智慧期中專題是跟誰同一組？', mode: 'current' }
    ],
    presetCorrections: [
      {
        label: '4/10 起調課改為每週五下午',
        claimId: 'C31',
        text: '老師宣布從 4 月 10 日開始，人工智慧課程改到每週五下午 14:00 上課，教室跟分組隊友小安不變。',
        validFrom: '2026-04-10'
      }
    ]
  };
}

function simpleHash(str) {
  let h = 2166136261 >>> 0;
  for (let i = 0; i < str.length; i++) {
    h ^= str.charCodeAt(i);
    h = Math.imul(h, 16777619) >>> 0;
  }
  return 'sha256_' + h.toString(16).padStart(8, '0');
}

function tokenizeChinese(text) {
  const dict = ['使用者', '小安', '看展', '當代藝術展', '活動日期', '同行者', '集合地點', '展館入口', '展覽票價', '待確認', '4 月 10 日', '4 月 12 日', '美式咖啡', '無糖烏龍茶', '日常飲品偏好', '每週三', '每週五', '人工智慧', '理工大樓', 'B204'];
  const tokens = [];
  const clean = text.toLowerCase();
  dict.forEach(w => {
    if (clean.includes(w.toLowerCase())) tokens.push(w);
  });
  const stripped = clean.replace(/[^\u4e00-\u9fa5a-z0-9]/g, '');
  for (let i = 0; i < stripped.length - 1; i++) {
    const bg = stripped.slice(i, i + 2);
    if (!tokens.includes(bg)) tokens.push(bg);
  }
  return tokens.slice(0, 14);
}

function computeSemanticVector(text) {
  const v = [0.1, 0.1, 0.1, 0.1, 0.1, 0.1];
  if (/日期|哪天|幾號|4\s*月|時候|原先|原本|改期|星期|每週/.test(text)) v[0] += 0.85;
  if (/展|藝術|參觀|出遊|活動|門票|票價/.test(text)) v[1] += 0.8;
  if (/小安|同行|誰|陪|朋友|同組/.test(text)) v[2] += 0.8;
  if (/地點|哪裡|入口|展館|教室|理工|集合/.test(text)) v[3] += 0.8;
  if (/咖啡|茶|烏龍|美式|飲料|喝|偏好|點餐/.test(text)) v[4] += 0.9;
  if (/人工智慧|課|每週|週三|週五|學期/.test(text)) v[5] += 0.85;
  const norm = Math.sqrt(v.reduce((acc, x) => acc + x * x, 0)) || 1;
  return v.map(x => Number((x / norm).toFixed(3)));
}

function cosineSim(v1, v2) {
  let s = 0;
  for (let i = 0; i < Math.min(v1.length, v2.length); i++) s += v1[i] * v2[i];
  return Number(Math.max(0, Math.min(1, s)).toFixed(4));
}

function rebuildMemorySearchTable(state) {
  state.memory_search = state.memories.map(m => {
    const search_text = `人物：${m.subject_id}；事件：${m.event_id}；關係：${m.relation}；值：${m.value}；語氣：${m.modality}`;
    const tokens = tokenizeChinese(search_text);
    const vec = computeSemanticVector(search_text);
    return {
      memory_id: m.id,
      search_text,
      text_hash: simpleHash(search_text),
      tokens_json: JSON.stringify(tokens),
      vector_json: JSON.stringify(vec),
      embedding_model: 'text-embedding-3-small',
      dimension: 6,
      prep_version: 'jieba-v1'
    };
  });
}

function runHybridRetrieval(state, queryText, mode, queryDate) {
  rebuildMemorySearchTable(state);
  const qTokens = tokenizeChinese(queryText);
  const qVec = computeSemanticVector(queryText);

  const docs = state.memories.map(m => {
    const ms = state.memory_search.find(s => s.memory_id === m.id);
    const tokens = JSON.parse(ms.tokens_json);
    const vec = JSON.parse(ms.vector_json);
    return { memory: m, ms, tokens, vec };
  });

  const N = docs.length || 1;
  const avgdl = docs.reduce((s, d) => s + d.tokens.length, 0) / N || 1;
  const k1 = 1.5, b = 0.75;

  docs.forEach(d => {
    let score = 0;
    qTokens.forEach(qt => {
      const df = docs.filter(doc => doc.tokens.includes(qt)).length;
      const idf = Math.log(1 + (N - df + 0.5) / (df + 0.5));
      const tf = d.tokens.filter(t => t === qt).length;
      if (tf > 0) {
        score += idf * ((tf * (k1 + 1)) / (tf + k1 * (1 - b + b * (d.tokens.length / avgdl))));
      }
    });
    d.bm25 = Number(Math.max(0, score).toFixed(4));
    d.cosine = cosineSim(qVec, d.vec);
  });

  const bm25Sorted = [...docs].sort((a, b2) => b2.bm25 - a.bm25 || a.memory.id.localeCompare(b2.memory.id));
  bm25Sorted.forEach((d, idx) => { d.bm25Rank = idx + 1; });

  const vecSorted = [...docs].sort((a, b2) => b2.cosine - a.cosine || a.memory.id.localeCompare(b2.memory.id));
  vecSorted.forEach((d, idx) => { d.vecRank = idx + 1; });

  docs.forEach(d => {
    d.rrfScore = Number((1 / (60 + d.bm25Rank) + 1 / (60 + d.vecRank)).toFixed(5));
    const m = d.memory;
    if (m.status === 'corrected') {
      d.eligible = false;
    } else if (mode === 'original') {
      const hasHistorical = state.memories.some(x => x.logical_id === m.logical_id && x.status === 'historical');
      d.eligible = hasHistorical ? (m.status === 'historical') : (m.status === 'current');
    } else if (mode === 'at_date') {
      const fromOk = !m.valid_from || queryDate >= m.valid_from;
      const toOk = !m.valid_to || queryDate < m.valid_to;
      d.eligible = fromOk && toOk;
    } else {
      d.eligible = (m.status === 'current');
    }
  });

  return [...docs].sort((a, b2) => {
    if (a.eligible !== b2.eligible) return a.eligible ? -1 : 1;
    return b2.rrfScore - a.rrfScore || a.memory.id.localeCompare(b2.memory.id);
  });
}

