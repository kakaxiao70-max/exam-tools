/* 06 离线背单词 — 艾宾浩斯 */
const KEY = 'exam_words';
const $ = (id) => document.getElementById(id);
const toast = (msg) => {
  const el = $('toast');
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.remove('show'), 1800);
};

const MIN = 60 * 1000;
const DAY = 24 * 60 * MIN;

function coreWords() {
  const raw = [
    ['abandon', '/əˈbændən/', 'v. 放弃；抛弃', 'He abandoned his plan.'],
    ['abstract', '/ˈæbstrækt/', 'adj. 抽象的 n. 摘要', 'Abstract art is hard to define.'],
    ['accelerate', '/əkˈseləreɪt/', 'v. 加速；促进', 'The car accelerated quickly.'],
    ['accomplish', '/əˈkʌmplɪʃ/', 'v. 完成；实现', 'She accomplished her goal.'],
    ['accurate', '/ˈækjərət/', 'adj. 精确的', 'The report is accurate.'],
    ['achieve', '/əˈtʃiːv/', 'v. 达到；取得', 'He achieved success.'],
    ['acquire', '/əˈkwaɪər/', 'v. 获得；学到', 'Children acquire language naturally.'],
    ['adapt', '/əˈdæpt/', 'v. 适应；改编', 'Adapt to the new environment.'],
    ['adequate', '/ˈædɪkwət/', 'adj. 足够的；适当的', 'Adequate sleep matters.'],
    ['adjust', '/əˈdʒʌst/', 'v. 调整；适应', 'Adjust the volume.'],
    ['admire', '/ədˈmaɪər/', 'v. 钦佩；欣赏', 'I admire his courage.'],
    ['adopt', '/əˈdɒpt/', 'v. 采用；收养', 'Adopt a new method.'],
    ['advance', '/ədˈvɑːns/', 'v./n. 前进；进步', 'Technology advances rapidly.'],
    ['advocate', '/ˈædvəkeɪt/', 'v. 提倡 n. 倡导者', 'Advocate for education reform.'],
    ['affect', '/əˈfekt/', 'v. 影响', 'Weather affects mood.'],
    ['afford', '/əˈfɔːrd/', 'v. 负担得起', 'Can you afford it?'],
    ['allocate', '/ˈæləkeɪt/', 'v. 分配；拨出', 'Allocate resources wisely.'],
    ['ambition', '/æmˈbɪʃn/', 'n. 雄心；野心', 'Her ambition is clear.'],
    ['analyze', '/ˈænəlaɪz/', 'v. 分析', 'Analyze the data carefully.'],
    ['anticipate', '/ænˈtɪsɪpeɪt/', 'v. 预期；预料', 'Anticipate market changes.'],
    ['apparent', '/əˈpærənt/', 'adj. 明显的；表面上的', 'The reason is apparent.'],
    ['appreciate', '/əˈpriːʃieɪt/', 'v. 感激；欣赏；理解', 'I appreciate your help.'],
    ['approach', '/əˈprəʊtʃ/', 'v./n. 接近；方法', 'A new approach to teaching.'],
    ['appropriate', '/əˈprəʊpriət/', 'adj. 恰当的', 'Wear appropriate clothes.'],
    ['approve', '/əˈpruːv/', 'v. 批准；赞成', 'The plan was approved.'],
    ['arise', '/əˈraɪz/', 'vi. 出现；产生', 'Problems may arise.'],
    ['assess', '/əˈses/', 'v. 评估', 'Assess the risk.'],
    ['assign', '/əˈsaɪn/', 'v. 分配；指派', 'Assign tasks to the team.'],
    ['assist', '/əˈsɪst/', 'v. 协助', 'Assist the patients.'],
    ['assume', '/əˈsjuːm/', 'v. 假定；承担', 'Assume nothing.'],
    ['assure', '/əˈʃʊər/', 'v. 保证；使确信', 'I assure you it is safe.'],
    ['attach', '/əˈtætʃ/', 'v. 附上；依恋', 'Attach the file.'],
    ['attain', '/əˈteɪn/', 'v. 达到；获得', 'Attain a higher level.'],
    ['attempt', '/əˈtempt/', 'v./n. 尝试', 'Attempt the impossible.'],
    ['attitude', '/ˈætɪtjuːd/', 'n. 态度', 'A positive attitude helps.'],
    ['attract', '/əˈtrækt/', 'v. 吸引', 'The city attracts tourists.'],
    ['authority', '/ɔːˈθɒrəti/', 'n. 权威；当局', 'The authority approved it.'],
    ['available', '/əˈveɪləbl/', 'adj. 可获得的；有空的', 'Tickets are available.'],
    ['average', '/ˈævərɪdʒ/', 'n./adj. 平均（的）', 'On average, it takes two hours.'],
    ['avoid', '/əˈvɔɪd/', 'v. 避免', 'Avoid making mistakes.'],
  ];
  return raw.map((w, i) => ({
    id: 'w' + (i + 1),
    word: w[0],
    phonetic: w[1],
    meaning: w[2],
    example: w[3],
  }));
}

function emptyProgress(wordId) {
  return {
    wordId,
    box: 0, // Leitner-ish
    ease: 2.5,
    intervalMin: 0,
    due: 0,
    reps: 0,
    lapses: 0,
    lastRating: null,
    createdAt: 0,
  };
}

// SM-2 inspired with short intervals for offline study
function schedule(prog, rating) {
  // rating: 0 forgot, 1 fuzzy, 2 remember, 3 easy
  const now = Date.now();
  let { ease, intervalMin, reps, lapses } = prog;
  if (rating === 0) {
    lapses += 1;
    reps = 0;
    ease = Math.max(1.3, ease - 0.2);
    intervalMin = 10;
  } else if (rating === 1) {
    ease = Math.max(1.3, ease - 0.15);
    intervalMin = Math.max(60, Math.round(intervalMin * ease * 0.5) || 60);
    reps += 1;
  } else {
    reps += 1;
    if (rating === 2) ease = Math.min(2.8, ease + 0.05);
    if (rating === 3) ease = Math.min(3.0, ease + 0.1);
    if (reps === 1) intervalMin = 60 * 12; // 12h
    else if (reps === 2) intervalMin = 60 * 24 * 2;
    else intervalMin = Math.round(intervalMin * ease) || 60 * 24 * 4;
    if (rating === 1) intervalMin = Math.round(intervalMin * 0.6);
  }
  // cap
  intervalMin = Math.min(intervalMin, 60 * 24 * 60);
  return {
    ...prog,
    ease,
    reps,
    lapses,
    intervalMin,
    due: now + intervalMin * MIN,
    lastRating: rating,
    lastReview: now,
    createdAt: prog.createdAt || now,
  };
}

function load() {
  try {
    const s = JSON.parse(localStorage.getItem(KEY) || 'null');
    if (s && Array.isArray(s.words) && s.progress) {
      return {
        words: s.words,
        progress: s.progress,
        todayNew: s.todayNew || {},
        stats: s.stats || { studied: 0, correctSpell: 0, totalSpell: 0 },
      };
    }
  } catch (_) {}
  return {
    words: coreWords(),
    progress: {},
    todayNew: {},
    stats: { studied: 0, correctSpell: 0, totalSpell: 0 },
  };
}

let state = load();
function save() { localStorage.setItem(KEY, JSON.stringify(state)); }

function dayKey(d = new Date()) {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

function progOf(id) {
  if (!state.progress[id]) state.progress[id] = emptyProgress(id);
  return state.progress[id];
}

function dueWords(now = Date.now()) {
  return state.words.filter((w) => {
    const p = state.progress[w.id];
    if (!p) return true; // new
    if (!p.reps) return true;
    return p.due <= now;
  });
}

function newTodayCount() {
  return state.todayNew[dayKey()] || 0;
}

function isMastered(p) {
  if (!p || !p.reps) return false;
  return p.intervalMin >= 60 * 24 * 21 || (p.reps >= 4 && p.lapses === 0 && p.lastRating >= 2);
}

/* tabs */
$('tabs').addEventListener('click', (e) => {
  const btn = e.target.closest('button[data-tab]');
  if (!btn) return;
  document.querySelectorAll('#tabs button').forEach((b) => b.classList.remove('active'));
  btn.classList.add('active');
  const t = btn.dataset.tab;
  ['study', 'spell', 'bank', 'stats'].forEach((x) => $('tab-' + x).classList.toggle('hidden', x !== t));
  if (t === 'study') renderStudy();
  if (t === 'spell') renderSpell();
  if (t === 'bank') renderBank();
  if (t === 'stats') renderStats();
});

/* study flashcards */
let current = null;
let flipped = false;
const NEW_PER_DAY = 10;

function pickCard() {
  const now = Date.now();
  const due = state.words.filter((w) => {
    const p = state.progress[w.id];
    if (!p || !p.reps) return false;
    return p.due <= now;
  }).sort((a, b) => (state.progress[a.id].due - state.progress[b.id].due));

  if (due.length) return due[0];

  if (newTodayCount() < NEW_PER_DAY) {
    const fresh = state.words.find((w) => {
      const p = state.progress[w.id];
      return !p || !p.reps;
    });
    if (fresh) return fresh;
  }
  // fallback: any word with earliest due
  const sorted = state.words.slice().sort((a, b) => {
    const pa = state.progress[a.id] || { due: 0 };
    const pb = state.progress[b.id] || { due: 0 };
    return pa.due - pb.due;
  });
  return sorted[0] || null;
}

function renderStudy() {
  const due = dueWords().length;
  $('queueBadge').textContent = `待复习 ${due}`;
  $('newBadge').textContent = `今日新词 ${newTodayCount()}/${NEW_PER_DAY}`;
  current = pickCard();
  flipped = false;
  $('rating').classList.add('hidden');
  if (!current) {
    $('flash').innerHTML = '<div class="empty">词库为空</div>';
    return;
  }
  drawFlash();
}

function drawFlash() {
  const w = current;
  if (!w) return;
  if (!flipped) {
    $('flash').innerHTML = `
      <div class="word">${escapeHtml(w.word)}</div>
      <div class="phonetic">${escapeHtml(w.phonetic || '')}</div>
      <div class="hint">点击翻面</div>`;
    $('rating').classList.add('hidden');
  } else {
    const p = progOf(w.id);
    $('flash').innerHTML = `
      <div class="word" style="font-size:28px">${escapeHtml(w.word)}</div>
      <div class="phonetic">${escapeHtml(w.phonetic || '')}</div>
      <div class="meaning">${escapeHtml(w.meaning)}</div>
      <div class="example">${escapeHtml(w.example || '')}</div>
      <div class="hint">间隔 ${fmtInterval(p.intervalMin)} · 复习 ${p.reps} 次</div>`;
    $('rating').classList.remove('hidden');
  }
}

function fmtInterval(min) {
  if (!min) return '新词';
  if (min < 60) return min + ' 分钟';
  if (min < 60 * 24) return Math.round(min / 60) + ' 小时';
  return Math.round(min / 60 / 24) + ' 天';
}

function flip() {
  flipped = !flipped;
  drawFlash();
}

$('flash').addEventListener('click', flip);
$('flipBtn').addEventListener('click', flip);

$('rating').addEventListener('click', (e) => {
  const btn = e.target.closest('[data-r]');
  if (!btn || !current) return;
  const rating = +btn.dataset.r;
  const p = progOf(current.id);
  const isNew = !p.reps;
  state.progress[current.id] = schedule(p, rating);
  if (isNew && rating > 0) {
    state.todayNew[dayKey()] = newTodayCount() + 1;
  }
  state.stats.studied += 1;
  save();
  renderStudy();
  toast(['10 分钟后再见', '约 1 天后再见', '已安排后续复习', '掌握更牢了'][rating]);
});

/* spell */
let spellWord = null;
let spellResult = { ok: 0, total: 0 };

function nextSpell() {
  const pool = dueWords();
  spellWord = pool.length ? pool[Math.floor(Math.random() * pool.length)] : state.words[Math.floor(Math.random() * state.words.length)];
  $('spellInput').value = '';
  $('spellFeedback').innerHTML = '';
  $('spellPrompt').textContent = spellWord ? `释义：${spellWord.meaning}` : '词库为空';
  $('spellScore').textContent = `${spellResult.ok} / ${spellResult.total}`;
}

function renderSpell() {
  if (!spellWord) nextSpell();
}

$('spellCheck').addEventListener('click', () => {
  if (!spellWord) return;
  const ans = $('spellInput').value.trim().toLowerCase();
  const ok = ans === spellWord.word.toLowerCase();
  spellResult.total += 1;
  state.stats.totalSpell += 1;
  if (ok) {
    spellResult.ok += 1;
    state.stats.correctSpell += 1;
    const p = progOf(spellWord.id);
    state.progress[spellWord.id] = schedule(p, Math.min(3, (p.lastRating || 2) + 1));
    $('spellFeedback').innerHTML = `<div class="list-item" style="background:var(--success-soft);border:0"><span class="badge ok">正确</span> ${escapeHtml(spellWord.word)}</div>`;
  } else {
    const p = progOf(spellWord.id);
    state.progress[spellWord.id] = schedule(p, 0);
    $('spellFeedback').innerHTML = `<div class="list-item" style="background:var(--danger-soft);border:0"><span class="badge bad">错误</span> 正确拼写：<strong>${escapeHtml(spellWord.word)}</strong></div>`;
  }
  save();
  $('spellScore').textContent = `${spellResult.ok} / ${spellResult.total}`;
});

$('spellSkip').addEventListener('click', () => {
  if (!spellWord) return;
  $('spellFeedback').innerHTML = `<div class="list-item"><strong>${escapeHtml(spellWord.word)}</strong> · ${escapeHtml(spellWord.meaning)}</div>`;
});

$('spellNext').addEventListener('click', nextSpell);
$('spellInput').addEventListener('keydown', (e) => {
  if (e.key === 'Enter') $('spellCheck').click();
});

/* bank */
function renderBank() {
  const q = $('searchWord').value.trim().toLowerCase();
  let words = state.words;
  if (q) words = words.filter((w) => (w.word + w.meaning).toLowerCase().includes(q));
  $('wordList').innerHTML = words.slice(0, 80).map((w) => {
    const p = state.progress[w.id] || emptyProgress(w.id);
    return `<div class="list-item">
      <div class="row spread mb-8">
        <strong>${escapeHtml(w.word)}</strong>
        <span class="muted mono">${fmtInterval(p.intervalMin)}</span>
      </div>
      <div class="muted">${escapeHtml(w.phonetic || '')} · ${escapeHtml(w.meaning)}</div>
      <div class="row mt-8">
        <button class="btn sm" data-reset="${w.id}">重置进度</button>
      </div>
    </div>`;
  }).join('') || '<div class="empty">无匹配单词</div>';

  $('wordList').querySelectorAll('[data-reset]').forEach((btn) => {
    btn.addEventListener('click', () => {
      delete state.progress[btn.dataset.reset];
      save();
      renderBank();
      toast('已重置');
    });
  });
}

$('searchWord').addEventListener('input', renderBank);

$('addWordBtn').addEventListener('click', () => {
  const word = prompt('单词：');
  if (!word) return;
  const meaning = prompt('释义：') || '';
  const phonetic = prompt('音标（可空）：') || '';
  state.words.push({
    id: 'w' + Date.now(),
    word: word.trim(),
    meaning: meaning.trim(),
    phonetic: phonetic.trim(),
    example: '',
  });
  save();
  renderBank();
  toast('已添加');
});

$('importCsv').addEventListener('click', () => $('csvFile').click());
$('csvFile').addEventListener('change', async (e) => {
  const file = e.target.files[0];
  if (!file) return;
  const text = await file.text();
  const lines = text.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
  let n = 0;
  for (const line of lines) {
    const parts = line.split(/[,，\t]/).map((s) => s.trim());
    if (parts.length >= 2 && parts[0] && !/word|单词/i.test(parts[0])) {
      state.words.push({
        id: 'w' + Date.now() + '_' + n,
        word: parts[0],
        phonetic: parts[1] && /^[\/[]/.test(parts[1]) ? parts[1] : '',
        meaning: parts[2] || parts[1] || '',
        example: parts[3] || '',
      });
      n += 1;
    }
  }
  save();
  renderBank();
  toast(`导入 ${n} 个单词`);
  e.target.value = '';
});

function renderStats() {
  const total = state.words.length;
  const learned = state.words.filter((w) => (state.progress[w.id]?.reps || 0) > 0).length;
  const mastered = state.words.filter((w) => isMastered(state.progress[w.id])).length;
  const due = dueWords().length;
  $('stTotal').textContent = total;
  $('stLearning').textContent = learned;
  $('stMastered').textContent = mastered;
  $('stDue').textContent = due;
  $('masterBar').style.width = (total ? Math.round(mastered / total * 100) : 0) + '%';
}

function escapeHtml(s) {
  return String(s ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

renderStudy();
