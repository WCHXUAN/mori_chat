/* 正式日記與個人紀錄。所有使用者文字均以 textContent 顯示。 */
window.MoriProduct = (() => {
  const today = () => new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Taipei' }).format(new Date());
  const element = (tag, label, className = '') => {
    const node = document.createElement(tag);
    node.className = className;
    if (label !== undefined) node.textContent = label;
    return node;
  };
  const button = (label, action) => {
    const node = element('button', label, 'border border-neutral-300 rounded-xl px-3 py-1.5 hover:bg-neutral-100 disabled:opacity-50');
    node.type = 'button';
    node.addEventListener('click', async () => {
      node.disabled = true;
      try { await action(); } catch (error) { report(error.message); }
      finally { node.disabled = false; }
    });
    return node;
  };
  const panel = () => element('section', undefined, 'bg-white border border-neutral-200 rounded-2xl p-5 space-y-3');
  const row = () => element('div', undefined, 'flex flex-wrap items-center gap-2');
  const control = (tag, name) => {
    const node = element(tag, undefined, 'border border-neutral-300 rounded-xl p-2 w-full bg-white');
    node.setAttribute('aria-label', name);
    return node;
  };
  const status = element('p', '', 'text-sm text-neutral-700 whitespace-pre-wrap');
  status.setAttribute('role', 'status');
  const report = message => { status.textContent = message; };
  const api = async (path, payload) => {
    const response = await fetch(path, payload === undefined ? { cache: 'no-store' } : {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload)
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.message || '目前無法完成操作。');
    return result;
  };
  const entryText = data => data.paragraphs.map(paragraph => paragraph.map(line => line.text).join('\n')).join('\n\n');
  const root = element('div', undefined, 'mori-topics w-full max-w-4xl mx-auto py-5 space-y-4');
  let currentPage, selectedDay, epoch = 0, diaryFields;
  let topicTimer, topicSignature;

  function appendSources(parent, messages, memories, opened = false) {
    if (!messages.length && !memories.length) return;
    const details = element('details', undefined, 'text-sm border-l-2 border-neutral-200 pl-3');
    details.open = opened;
    details.append(element('summary', '查看來源', 'cursor-pointer'));
    for (const memory of memories) {
      details.append(element('p', [memory.subject_id, memory.relation, memory.value,
        memory.valid_from, memory.status === 'corrected' ? '已更正' : memory.modality].filter(Boolean).join(' · ')));
      for (const source of (memory.sources || [])) {
        appendMessage({ id: source.message_id, text: source.message_text, sent_at: source.sent_at }, source.quote);
      }
    }
    function appendMessage(message, quote) {
      details.append(element('blockquote', quote || message.text, 'whitespace-pre-wrap text-neutral-600'));
      details.append(element('small', message.sent_at));
      if (message.id && !message.id.startsWith('U_CORR_')) {
        details.append(button('查看原始訊息', () => openJumpConfirmModal(null, message)));
      }
    }
    for (const message of messages) appendMessage(message);
    parent.append(details);
  }

  async function openCorrection(holder, claimId, sentence, refresh, selectedText = '', initial = '') {
    const area = panel();
    holder.replaceChildren(area);
    area.append(element('h3', '修改這句', 'font-semibold'), element('blockquote', selectedText || sentence));
    const state = element('div', undefined, 'space-y-2');
    const input = control('textarea', '修正說明');
    input.value = initial;
    input.placeholder = '例如：我記錯了，當時說的是小安的偏好。';
    const actions = row();
    function display(data) {
      state.replaceChildren();
      if (!data) return;
      for (const turn of data.turns) state.append(element('p', turn, 'text-sm whitespace-pre-wrap'));
      if (data.question) state.append(element('p', data.question));
      const draft = data.draft;
      if (!draft) return;
      state.append(element('p', draft.reason, 'font-medium'));
      if (draft.operation !== 'reword' && draft.operation !== 'add_facts') state.append(element('p',
        [draft.before.value, draft.after.value, draft.after.valid_from].filter(Boolean).join(' → ')));
      for (const change of draft.claims.filter(item => item.decision === 'rewrite')) {
        state.append(element('small', change.note_id?.startsWith('DIARY_') ? change.note_id.slice(6) + ' 日記' : '個人紀錄'),
          element('del', change.before_sentence, 'block text-neutral-500'),
          element('ins', change.after_sentence, 'block text-neutral-800'));
      }
      state.append(button('確認修正', async () => {
        await api('/corrections/confirm', { preview_id: draft.preview_id, request_id: draft.request_id });
        await refresh();
        report('已儲存修正。');
      }));
    }
    actions.append(button('取得預覽／補充', async () => {
      const instruction = input.value.trim();
      if (!instruction) throw new Error('請輸入修正說明。');
      report('正在判讀修正內容…');
      const result = await api('/corrections/preview', { claim_id: claimId, instruction, selected_text: selectedText });
      input.value = '';
      display(result.data);
      report('');
    }), button('取消', async () => {
      await api('/corrections/cancel', { claim_id: claimId });
      holder.replaceChildren();
      report('已取消草稿。');
    }));
    area.append(input, actions, state);
    display((await api('/corrections/draft?claim=' + encodeURIComponent(claimId))).data);
    input.focus();
  }

  function addCorrection(parent, claim, text, refresh) {
    const holder = element('div');
    const selectedText = () => {
      const selection = window.getSelection();
      if (!selection || !parent.contains(selection.anchorNode) || !parent.contains(selection.focusNode)) return '';
      const selected = selection.toString().trim();
      return text.includes(selected) ? selected : '';
    };
    let beforeClick = '';
    const action = button('修正這句', async () => {
      const selected = selectedText() || beforeClick;
      beforeClick = '';
      await openCorrection(holder, claim, text, refresh, selected);
    });
    action.addEventListener('pointerdown', () => { beforeClick = selectedText(); });
    parent.append(action, holder);
  }

  const dirty = () => diaryFields && (diaryFields.input.value !== diaryFields.text ||
    diaryFields.title.value !== diaryFields.savedTitle);

  const byId = id => document.getElementById(id);
  const autoAttempted = new Set();
  const generating = new Map();

  function chooseDay(day) {
    if (day && day <= today() && (!dirty() || window.confirm('捨棄尚未儲存的日記編輯？'))) {
      showDiary(day).catch(error => report(error.message));
    }
  }

  function fillCalendar(day, items) {
    const month = day.slice(0, 7);
    const [year, m] = month.split('-').map(Number);
    byId('journalMonth').textContent = year + ' 年 ' + m + ' 月';
    const shift = delta => {
      const target = new Date(Date.UTC(year, m - 1 + delta, 1)).toISOString().slice(0, 10);
      chooseDay(target);
    };
    const next = button('下個月', () => shift(1));
    next.disabled = month >= today().slice(0, 7);
    byId('journalMonthControls').replaceChildren(button('上個月', () => shift(-1)), next,
      button('今天', () => chooseDay(today())));
    const lookup = new Map(items.map(item => [item.date, item]));
    function dayButton(key, compact) {
      const item = lookup.get(key);
      const label = (compact ? Number(key.slice(-2)) : key.slice(5)) + (item ? ' ·' : '');
      const node = button(label, () => chooseDay(key));
      node.setAttribute('aria-label', key + (item?.has_diary ? ' 有日記' : item?.user_messages ? ' 有聊天' : ''));
      node.setAttribute('aria-pressed', String(key === day));
      node.disabled = key > today();
      if (key === day) node.classList.add('bg-neutral-100', 'font-semibold');
      return node;
    }
    byId('dateCardsContainer').replaceChildren(...[...new Set([day, ...lookup.keys()])].sort()
      .map(key => dayButton(key, false)));
    const cells = [];
    for (let i = 0; i < new Date(Date.UTC(year, m - 1, 1)).getUTCDay(); i++) cells.push(element('span'));
    for (let i = 1; i <= new Date(Date.UTC(year, m, 0)).getUTCDate(); i++) {
      cells.push(dayButton(month + '-' + String(i).padStart(2, '0'), true));
    }
    byId('calendarDaysGrid').replaceChildren(...cells);
  }

  function showEditor(data, holder, day) {
    if (diaryFields) return;
    const title = control('input', '日記標題');
    const input = control('textarea', '日記內容');
    title.value = data.title || '我的日記';
    input.value = entryText(data);
    input.rows = 8;
    const preview = element('div', undefined, 'space-y-2');
    const form = panel();
    diaryFields = { input, title, text: input.value, savedTitle: title.value };
    form.append(title, input, row(), preview);
    form.children[2].append(button('儲存日記', async () => {
      const result = await api('/api/diary/save', { date: day, title: title.value, text: input.value, revision: data.revision });
      await showDiary(day, false);
      report(result.changes.length ? '已儲存日記文字。' : '已儲存日記。');
    }), button('取消編輯', () => {
      if (!dirty() || window.confirm('捨棄尚未儲存的日記編輯？')) {
        diaryFields = null;
        holder.replaceChildren();
      }
    }), button('預覽文字差異', () => {
      const left = entryText(data).split('\n'), right = input.value.split('\n');
      while (left.length && right.length && left[0] === right[0]) { left.shift(); right.shift(); }
      while (left.length && right.length && left.at(-1) === right.at(-1)) { left.pop(); right.pop(); }
      preview.replaceChildren(element('del', left.join('\n') || '（空白）', 'block whitespace-pre-wrap'),
        element('ins', right.join('\n') || '（刪除）', 'block whitespace-pre-wrap'));
      const original = left.length === 1 && data.paragraphs.flat().find(claim => claim.text === left[0] && claim.memories.length);
      if (original && right.length === 1 && right[0] && title.value === diaryFields.savedTitle) {
        const slot = element('div');
        preview.append(button('判斷是否同步記憶', () => openCorrection(slot, original.claim_id, left[0],
          () => showDiary(day, false), '', '我將這句改成「' + right[0] + '」。請判斷是否涉及事實修正。')), slot);
      }
    }));
    holder.replaceChildren(form);
    input.focus();
  }

  function inspectManualClaim(claim, item, day) {
    const holder = element('div', undefined, 'space-y-2');
    item.append(button('檢查新事實', async () => {
      if (dirty()) throw new Error('請先儲存日記中的文字。');
      const result = await api('/api/diary/facts/preview', { claim_id: claim.claim_id });
      const draft = result.data.draft;
      holder.replaceChildren(element('p', result.data.question || draft?.reason || '這句沒有可新增的事實。'));
      if (!draft) return;
      for (const fact of draft.facts) holder.append(element('p',
        [fact.subject_id, fact.relation, fact.value, fact.modality].join(' · ')));
      holder.append(button('確認加入記憶', async () => {
        const result = await api('/corrections/confirm', { preview_id: draft.preview_id, request_id: draft.request_id });
        await showDiary(day, false);
        report(result.pending_reviews?.length ? '請前往「我的」處理待確認項目。' : '已加入記憶。');
      }), button('取消', async () => {
        await api('/corrections/cancel', { claim_id: claim.claim_id });
        holder.replaceChildren();
      }));
    }), holder);
  }

  async function organizeDay(day, request, retry) {
    if (dirty()) return report('請先儲存或取消編輯。');
    report('正在整理這一天，已保存的日記仍可閱讀…');
    const task = generating.get(day) || api('/api/diary/generate', { date: day, retry });
    generating.set(day, task);
    try {
      const result = await task;
      if (request === epoch && !diaryFields) {
        await showDiary(day, false);
        if (currentPage === 'notes' && selectedDay === day) report(result.warning ||
          (result.state === 'empty' ? '這天沒有可整理的聊天。' : '已讀取整理結果。'));
      }
    } catch (error) {
      if (request === epoch) report(error.message + ' 可用「AI 整理這一天」重試。');
    } finally {
      if (generating.get(day) === task) generating.delete(day);
    }
  }

  async function showDiary(day = selectedDay || today(), automatic = true) {
    const request = ++epoch;
    selectedDay = day;
    diaryFields = null;
    const paragraphs = byId('detailNoteParagraphs');
    const related = byId('relatedDayNotesWrap');
    closeDiaryDrawer();
    byId('detailDateBadge').textContent = day;
    byId('detailNoteTitle').textContent = '';
    byId('detailTopicTag').textContent = '';
    paragraphs.replaceChildren(status);
    related.replaceChildren();
    report('正在讀取日記…');
    const [data, dates] = await Promise.all([
      api('/api/diary?date=' + encodeURIComponent(day)), api('/api/diary/dates?month=' + day.slice(0, 7))
    ]);
    if (request !== epoch) return;
    fillCalendar(day, dates.dates);
    byId('detailNoteTitle').textContent = data.title || '我的日記';
    byId('detailTopicTag').textContent = dates.dates.find(item => item.date === day)?.has_diary ? '已保存' : '';
    const editor = element('div');
    const edit = button(data.revision ? '編輯日記' : '寫日記', () => showEditor(data, editor, day));
    const organize = button('AI 整理這一天', () => organizeDay(day, request, true));
    paragraphs.replaceChildren(status);
    for (const lines of data.paragraphs) {
      const para = element('p', undefined, 'leading-loose whitespace-pre-wrap');
      lines.forEach(claim => {
        const sentence = element('span', claim.text, claim.memories.length ? 'journal-claim' : '');
        if (claim.memories.length || claim.messages.length) {
          sentence.classList.add('cursor-pointer');
          sentence.title = claim.memories.length ? '查看來源或反白修正' : '查看來源';
          sentence.tabIndex = 0;
          const inspect = () => {
            const selection = window.getSelection();
            const fragment = selection && sentence.contains(selection.anchorNode) && sentence.contains(selection.focusNode)
              ? selection.toString().trim() : '';
            if (claim.memories.length && fragment && claim.text.includes(fragment)) {
              openJournalCorrection(claim, fragment, day);
            } else if (!selection || selection.isCollapsed) {
              openJournalSources(claim, day);
            }
          };
          sentence.addEventListener('mouseup', inspect);
          sentence.addEventListener('keyup', event => { if (event.key === 'Enter') inspect(); });
          sentence.addEventListener('contextmenu', event => {
            if (!claim.memories.length) return;
            event.preventDefault();
            inspect();
          });
        }
        para.append(sentence);
      });
      paragraphs.append(para);
    }
    const actionable = data.paragraphs.flat().filter(claim => claim.memories.length || claim.messages.length ||
      claim.origin === 'manual' && claim.text.trim());
    const sources = element('details');
    sources.append(element('summary', '來源與逐句修正', 'text-sm cursor-pointer'));
    for (const claim of actionable) {
      const slot = row();
      slot.append(element('small', claim.text));
      if (claim.memories.length || claim.messages.length) slot.append(button('查看句子來源', () => openJournalSources(claim, day)));
      if (!claim.memories.length) inspectManualClaim(claim, slot, day);
      sources.append(slot);
    }
    const actions = row();
    actions.append(edit, organize);
    paragraphs.append(actions, editor);
    if (actionable.length) paragraphs.append(sources);
    if (data.history.length) {
      const history = element('details');
      history.append(element('summary', '日記歷史', 'cursor-pointer'));
      for (const version of data.history) {
        const item = element('details');
        item.append(element('summary', '第 ' + version.revision + ' 版 · ' + version.recorded_at),
          element('p', version.title), element('p', version.contents.map(c => c.sentence).join('\n'), 'whitespace-pre-wrap'));
        history.append(item);
      }
      paragraphs.append(history);
    }
    const neighbors = data.related?.length ? data.related : dates.dates.filter(item => item.date !== day && item.has_diary).slice(0, 4);
    if (neighbors.length) related.append(element('h3', data.related?.length ? '相關日記' : '這個月的其他日記', 'text-sm font-medium'),
      ...neighbors.map(item => button(item.title ? item.date + ' · ' + item.title : item.date, () => chooseDay(item.date))));
    report(generating.has(day) ? '正在整理這一天…' :
      data.state === 'failed' || data.state === 'partial' ? '部分內容等待處理，可用「AI 整理這一天」重試。' :
      !data.revision && !data.needs_generation ? '這一天還沒有日記。' : '');
    const attempt = day + ':' + data.generation_key;
    if (automatic && (generating.has(day) || data.needs_generation && !autoAttempted.has(attempt))) {
      autoAttempted.add(attempt);
      void organizeDay(day, request, false);
    }
  }

  function closeDiaryDrawer() {
    const drawer = byId('noteActionDrawer');
    drawer.classList.add('hidden');
    drawer.querySelector('.journal-form')?.remove();
  }

  function diaryDrawer() {
    closeDiaryDrawer();
    const drawer = byId('noteActionDrawer');
    const slot = element('div', undefined, 'journal-form space-y-2');
    for (const child of drawer.children) child.classList.add('mori-demo-contents');
    drawer.append(slot);
    drawer.classList.remove('hidden');
    slot.append(button('收合', closeDiaryDrawer));
    const content = element('div');
    slot.append(content);
    drawer.scrollIntoView({ block: 'nearest' });
    return content;
  }

  function openJournalSources(claim, day) {
    const holder = diaryDrawer();
    holder.append(element('p', claim.text));
    appendSources(holder, claim.messages, claim.memories, true);
    if (claim.memories.length) holder.append(button('修正這句', () => openJournalCorrection(claim, '', day)));
  }

  function openJournalCorrection(claim, fragment, day) {
    if (dirty()) return report('請先儲存或取消編輯。');
    openCorrection(diaryDrawer(), claim.claim_id, claim.text, () => showDiary(day, false), fragment)
      .catch(error => report(error.message));
  }

  async function showTopics(refresh = false, polling = false) {
    clearTimeout(topicTimer);
    const request = ++epoch;
    diaryFields = null;
    if (!polling) report('正在讀取個人紀錄…');
    const [data, reviews] = await Promise.all([
      api('/api/topics/organize', { extract: refresh }), api('/api/memory/reviews')
    ]);
    if (request !== epoch) return;
    const pollTopics = () => {
      if (request !== epoch || currentPage !== 'my') return;
      if (document.hidden || root.querySelector('details[open],textarea:focus,input:focus') || !window.getSelection()?.isCollapsed) {
        topicTimer = setTimeout(pollTopics, 10000);
        return;
      }
      showTopics(false, true).catch(error => report(error.message));
    };
    topicTimer = setTimeout(pollTopics, 5000);
    const signature = JSON.stringify([data.claims, data.memories, reviews, data.extraction_status]);
    if (polling && signature === topicSignature) return;
    topicSignature = signature;
    root.replaceChildren(element('h1', '我的', 'text-2xl font-semibold'), status);
    const extractionState = data.extraction_status || {};
    report(data.extraction?.error || (extractionState.state === 'running' ? '正在整理聊天；完成後會自動更新。' :
      extractionState.parked ? `${extractionState.parked} 則訊息等待手動重試，已驗證記憶仍可閱讀。` :
      extractionState.pending ? `${extractionState.pending} 則訊息待整理（累積 8 則或閒置 10 分鐘觸發）。` : '') +
      (data.organization?.failed ? ' 部分個人紀錄整理未通過檢查，已保留原文。' : ''));
    root.append(button('整理聊天中的新記憶', () => showTopics(true)));
    const byId = new Map(data.memories.map(memory => [memory.id, memory]));
    const groups = new Map();
    for (const claim of data.claims) {
      const memory = byId.get(claim.memory_id);
      if (!memory || ['單次事件', '暫時性'].includes(memory.temporal_scope)) continue;
      const tag = memory.relation + ' ' + memory.topic_id;
      let category;
      if (/關係|家人|同事|同學|朋友|身分|身份|互動|相處|稱呼|認識/.test(tag)) category = '人物關係';
      else if (/樂器|興趣|攝影|練習|正在學|想學/.test(tag)) category = '興趣';
      else if (/進度|目標|計畫|持續|待辦|購買|願望|意向/.test(tag) || memory.temporal_scope === '階段性') category = '持續事項與目標';
      else if (/偏好|喜歡|常喝|平時|不愛|習慣|忌口/.test(tag) || memory.temporal_scope === '週期性') category = '偏好與習慣';
      else if (memory.temporal_scope === '長期性') category = '重要紀錄';
      if (!category) continue;
      const person = memory.subject_id === '使用者' ? '' : memory.subject_id;
      const key = [category, person].filter(Boolean).join(' · ');
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(claim);
    }
    for (const [title, claims] of groups) {
      const section = panel();
      section.append(element('h2', title, 'font-semibold'));
      const paragraph = element('p', undefined, 'leading-loose');
      const evidence = element('details');
      evidence.append(element('summary', '來源與歷程', 'cursor-pointer text-sm'));
      for (const claim of claims) {
        const block = element('div', undefined, 'space-y-1 border-b border-neutral-100 pb-2');
        const fragment = element('span', claim.sentence, 'cursor-pointer');
        fragment.title = '可反白句子中的文字後修正';
        fragment.addEventListener('mouseup', () => {
          const selection = window.getSelection();
          if (!selection || selection.isCollapsed || !fragment.contains(selection.anchorNode) ||
              !fragment.contains(selection.focusNode)) return;
          const selected = selection.toString().trim();
          if (!selected || !claim.sentence.includes(selected)) return;
          evidence.open = true;
          openCorrection(block.lastElementChild, claim.claim_id, claim.sentence, () => showTopics(), selected)
            .catch(error => report(error.message));
        });
        paragraph.append(fragment);
        block.append(element('small', claim.sentence));
        const memory = byId.get(claim.memory_id);
        if (memory) {
          appendSources(block, [], [memory]);
          const earlier = data.memories.filter(m => m.logical_id === memory.logical_id && m.id !== memory.id);
          if (earlier.length) {
            const versions = element('details');
            versions.append(element('summary', '歷史與修訂'));
            for (const old of earlier) {
              const state = old.status === 'corrected' ? '已更正' : '歷史狀態';
              versions.append(element('p', [state, old.value, old.valid_from, old.valid_to].filter(Boolean).join(' · ')));
              appendSources(versions, [], [old]);
            }
            block.append(versions);
          }
        }
        addCorrection(block, claim.claim_id, claim.sentence, () => showTopics());
        evidence.append(block);
      }
      section.append(paragraph, evidence);
      root.append(section);
    }
    if (!groups.size) root.append(element('p', '目前沒有長期紀錄。可以先聊天，再整理新記憶。'));
    if (reviews.reviews.length) {
      const section = panel();
      section.append(element('h2', '待確認的記憶', 'font-semibold'));
      const labels = { accept: '確認', replace: '後來改變', correct: '原先記錯', keep_both: '兩者皆保留', reject: '略過' };
      for (const item of reviews.reviews) {
        const choices = row();
        for (const action of item.actions) {
          choices.append(button(labels[action] || action, async () => {
            await api('/api/memory/reviews/resolve', { id: item.id, action });
            await showTopics();
          }));
        }
        section.append(element('p', item.question), choices);
      }
      root.append(section);
    }
  }

  return {
    open(page, mode) {
      const saved = mode === 'saved';
      byId('journalDemoLabel').classList.toggle('hidden', saved);
      byId('journalMonthControls').classList.toggle('hidden', !saved);
      const drawer = byId('noteActionDrawer');
      if (!saved) {
        drawer.querySelector('.journal-form')?.remove();
        for (const child of drawer.children) child.classList.remove('mori-demo-contents');
        byId('journalMonth').textContent = '2026 年 4 月';
      }
      for (const child of byId('pageMy').children) {
        if (!child.contains(byId('personalMemoryCardsGrid'))) child.classList.toggle('mori-demo-contents', saved);
      }
      if (!saved || page === 'chat') { currentPage = null; epoch++; root.remove(); return; }
      if (currentPage === page) return;
      currentPage = page;
      if (page === 'my') byId('personalMemoryCardsGrid').replaceChildren(root);
      (page === 'notes' ? showDiary() : showTopics()).catch(error => report(error.message));
    },
    canLeave() {
      return !dirty() || window.confirm('捨棄尚未儲存的日記編輯？');
    },
    reset() { diaryFields = null; currentPage = null; selectedDay = null; epoch++; root.remove(); autoAttempted.clear(); generating.clear(); }
  };
})();
