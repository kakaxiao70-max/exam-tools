/* 01 本地刷题工作台 */
const KEY = 'exam_quiz';

const $ = (id) => document.getElementById(id);
const toast = (msg) => {
  const el = $('toast');
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.remove('show'), 1800);
};

let state = load();
let session = { list: [], idx: 0, answers: [], startedAt: null, timerId: null };

function load() {
  try {
    const s = JSON.parse(localStorage.getItem(KEY) || 'null');
    if (s && Array.isArray(s.bank)) {
      return {
        bank: s.bank,
        wrongIds: Array.isArray(s.wrongIds) ? s.wrongIds : [],
        history: Array.isArray(s.history) ? s.history : [],
        qStats: s.qStats || {},
      };
    }
  } catch (_) {}
  return { bank: sampleBank(), wrongIds: [], history: [], qStats: {} };
}

function save() {
  localStorage.setItem(KEY, JSON.stringify(state));
}

function sampleBank() {
  const make = (id, chapter, stem, options, answer, explain = '') => ({
    id, chapter, stem, options, answer, explain,
  });
  return [
    make('q1', '政治', '我国的根本政治制度是（　）。', ['人民代表大会制度', '中国共产党领导的多党合作和政治协商制度', '民族区域自治制度', '基层群众自治制度'], 'A', '宪法规定，人民代表大会制度是我国的根本政治制度。'),
    make('q2', '政治', '马克思主义哲学的直接理论来源是（　）。', ['德国古典哲学', '英国古典政治经济学', '法国空想社会主义', '法国唯物主义'], 'A', '直接理论来源是德国古典哲学，主要是黑格尔和费尔巴哈。'),
    make('q3', '经济', '市场机制的核心是（　）。', ['价格机制', '供求机制', '竞争机制', '风险机制'], 'A', '价格机制是市场机制的核心机制。'),
    make('q4', '经济', '下列属于扩张性财政政策的是（　）。', ['减少政府支出', '提高税率', '增加政府支出', '提高存款准备金率'], 'C', '扩张性财政政策包括增支减收；提高准备金率属于紧缩性货币政策。'),
    make('q5', '法律', '根据宪法，我国的国家性质是（　）。', ['人民民主专政的社会主义国家', '人民代表大会制度', '单一制国家', '社会主义公有制国家'], 'A', '国体是人民民主专政，政体是人民代表大会制度。'),
    make('q6', '法律', '民事法律行为有效的条件不包括（　）。', ['行为人具有相应的民事行为能力', '意思表示真实', '不违反法律强制性规定', '必须采用书面形式'], 'D', '民事法律行为不一定采用书面形式，口头亦可。'),
    make('q7', '言语理解', '填入划横线最恰当的一项是：科技发展日新月异，学习必须保持____的态度。', ['墨守成规', '与时俱进', '固步自封', '因循守旧'], 'B', '与"日新月异"呼应，应选"与时俱进"。'),
    make('q8', '言语理解', '"他山之石，可以攻玉"比喻（　）。', ['善于向别人学习', '坚持独立自主', '注重内因作用', '强调外因决定'], 'A', '原意是借助外力提升自己，比喻虚心向他人学习。'),
    make('q9', '判断推理', '如果所有A都是B，所有B都是C，那么（　）。', ['所有C都是A', '所有A都是C', '有的C不是A', '无法确定'], 'B', '三段论：A⊂B⊂C，故所有A都是C。'),
    make('q10', '判断推理', '数列：2, 6, 12, 20, 30, （　）。', ['40', '42', '44', '48'], 'B', '差值为4,6,8,10，下一项差12，30+12=42。'),
    make('q11', '常识', '我国最长的河流是（　）。', ['黄河', '长江', '珠江', '黑龙江'], 'B', '长江全长约6300公里，是我国最长河流。'),
    make('q12', '常识', '下列不属于我国四大发明的是（　）。', ['造纸术', '印刷术', '地动仪', '火药'], 'C', '四大发明是造纸术、印刷术、火药、指南针；地动仪不是。'),
  ];
}

/* ---------- tabs ---------- */
$('tabs').addEventListener('click', (e) => {
  const btn = e.target.closest('button[data-tab]');
  if (!btn) return;
  document.querySelectorAll('#tabs button').forEach((b) => b.classList.remove('active'));
  btn.classList.add('active');
  const tab = btn.dataset.tab;
  ['practice', 'import', 'wrong', 'stats', 'bank'].forEach((t) => {
    $('tab-' + t).classList.toggle('hidden', t !== tab);
  });
  if (tab === 'wrong') renderWrong();
  if (tab === 'stats') renderStats();
  if (tab === 'bank') renderBank();
  if (tab === 'practice') refreshChapters();
});

/* ---------- parse ---------- */
function parseQuestions(text) {
  const blocks = text
    .split(/\n\s*\n/)
    .map((b) => b.trim())
    .filter(Boolean);
  const list = [];
  for (const block of blocks) {
    const lines = block.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
    if (!lines.length) continue;
    let stem = '';
    const options = [];
    let answer = '';
    let chapter = '未分类';
    let explain = '';
    let i = 0;

    const first = lines[0].replace(/^[\d]+[.、)．]\s*/, '');
    stem = first;
    i = 1;
    for (; i < lines.length; i++) {
      const line = lines[i];
      let m;
      if ((m = line.match(/^([A-Da-d])[.、)．:：]\s*(.+)$/))) {
        options.push(m[2].trim());
      } else if ((m = line.match(/^答案\s*[:：]\s*([A-Da-d]+)/i))) {
        answer = m[1].toUpperCase();
      } else if ((m = line.match(/^章节\s*[:：]\s*(.+)$/))) {
        chapter = m[1].trim();
      } else if ((m = line.match(/^解析\s*[:：]\s*(.+)$/))) {
        explain = m[1].trim();
      } else if (!answer && options.length === 0 && stem) {
        stem += '\n' + line;
      }
    }
    if (stem && options.length >= 2 && answer) {
      list.push({
        id: 'q' + Date.now() + '_' + list.length + '_' + Math.random().toString(36).slice(2, 6),
        chapter,
        stem,
        options,
        answer,
        explain,
      });
    }
  }
  return list;
}

let pending = [];

$('sampleBtn').addEventListener('click', () => {
  $('importText').value = `1. 我国的根本政治制度是（　）。
A. 人民代表大会制度
B. 政治协商制度
C. 民族区域自治制度
D. 基层群众自治制度
答案：A
章节：政治
解析：宪法规定人民代表大会制度是根本政治制度。

2. 市场机制的核心是（　）。
A. 竞争机制
B. 价格机制
C. 供求机制
D. 风险机制
答案：B
章节：经济`;
  toast('已填入示例');
});

$('parseBtn').addEventListener('click', () => {
  pending = parseQuestions($('importText').value);
  $('previewCard').classList.remove('hidden');
  $('previewCount').textContent = `共 ${pending.length} 题`;
  if (!pending.length) {
    $('previewBox').innerHTML = '<div class="empty">未解析到有效题目，请检查格式（需包含选项和答案）</div>';
    $('importBtn').disabled = true;
    return;
  }
  $('importBtn').disabled = false;
  $('previewBox').innerHTML = `<table>
    <tr><th>#</th><th>章节</th><th>题干</th><th>答案</th></tr>
    ${pending.map((q, i) => `<tr>
      <td>${i + 1}</td>
      <td>${escapeHtml(q.chapter)}</td>
      <td>${escapeHtml(q.stem.slice(0, 40))}${q.stem.length > 40 ? '…' : ''}</td>
      <td><strong>${q.answer}</strong></td>
    </tr>`).join('')}
  </table>`;
});

$('importBtn').addEventListener('click', () => {
  if (!pending.length) return;
  state.bank.push(...pending);
  save();
  toast(`已导入 ${pending.length} 题`);
  pending = [];
  $('importText').value = '';
  $('previewCard').classList.add('hidden');
  $('importBtn').disabled = true;
  refreshChapters();
});

function escapeHtml(s) {
  return String(s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

/* ---------- practice ---------- */
function refreshChapters() {
  const sel = $('chapterSelect');
  const chapters = [...new Set(state.bank.map((q) => q.chapter))];
  const cur = sel.value;
  sel.innerHTML = '<option value="">全部章节</option>' + chapters.map((c) => `<option value="${escapeHtml(c)}">${escapeHtml(c)}</option>`).join('');
  if (chapters.includes(cur)) sel.value = cur;
}

function shuffle(arr) {
  const a = arr.slice();
  for (let i = a.length - 1; i > 0; i--) {
    const j = Math.floor(Math.random() * (i + 1));
    [a[i], a[j]] = [a[j], a[i]];
  }
  return a;
}

$('startBtn').addEventListener('click', () => {
  const mode = $('modeSelect').value;
  const chapter = $('chapterSelect').value;
  const count = parseInt($('countSelect').value, 10);
  let pool = state.bank.slice();
  if (mode === 'wrong') pool = state.bank.filter((q) => state.wrongIds.includes(q.id));
  else if (chapter) pool = pool.filter((q) => q.chapter === chapter);
  if (!pool.length) {
    toast('没有可练题目');
    return;
  }
  let list = mode === 'chapter' && !chapter ? pool : shuffle(pool);
  if (mode === 'chapter' && chapter) list = pool;
  list = list.slice(0, count);
  session = { list, idx: 0, answers: new Array(list.length).fill(null), startedAt: Date.now(), timerId: null };
  $('quizResult').classList.add('hidden');
  $('quizArea').classList.remove('hidden');
  startTimer();
  renderQuestion();
});

function startTimer() {
  stopTimer();
  session.timerId = setInterval(() => {
    const sec = Math.floor((Date.now() - session.startedAt) / 1000);
    const m = String(Math.floor(sec / 60)).padStart(2, '0');
    const s = String(sec % 60).padStart(2, '0');
    $('timer').textContent = `${m}:${s}`;
  }, 500);
}

function stopTimer() {
  if (session.timerId) clearInterval(session.timerId);
  session.timerId = null;
}

function renderQuestion() {
  const q = session.list[session.idx];
  const total = session.list.length;
  const picked = session.answers[session.idx];
  const answered = picked != null;
  const letters = ['A', 'B', 'C', 'D', 'E', 'F'];

  $('quizArea').innerHTML = `
    <div class="card">
      <div class="row spread mb-12">
        <div class="q-meta">
          <span class="badge teal">${session.idx + 1} / ${total}</span>
          <span class="tag">${escapeHtml(q.chapter)}</span>
          ${state.wrongIds.includes(q.id) ? '<span class="badge bad">曾错</span>' : ''}
        </div>
      </div>
      <div class="progress mb-12"><span style="width:${((session.idx) / total) * 100}%"></span></div>
      <div class="stem">${escapeHtml(q.stem)}</div>
      <div class="option-list">
        ${q.options.map((opt, i) => {
          const key = letters[i];
          let cls = 'option';
          if (answered) {
            if (key === q.answer) cls += ' correct';
            else if (key === picked) cls += ' wrong';
          } else if (key === picked) cls += ' selected';
          return `<button class="${cls}" data-opt="${key}" ${answered ? 'disabled' : ''}>
            <span class="key">${key}</span><span>${escapeHtml(opt)}</span>
          </button>`;
        }).join('')}
      </div>
      ${answered ? `
        <div class="mt-12 list-item" style="background:${picked === q.answer ? 'var(--success-soft)' : 'var(--danger-soft)'};border-color:transparent">
          <div class="row tight mb-8">
            <span class="badge ${picked === q.answer ? 'ok' : 'bad'}">${picked === q.answer ? '回答正确' : '回答错误'}</span>
            <span class="muted">正确答案 ${q.answer} · 你的选择 ${picked || '未选'}</span>
          </div>
          ${q.explain ? `<div class="muted">${escapeHtml(q.explain)}</div>` : ''}
        </div>
        <div class="row mt-12">
          <button class="btn primary" id="nextBtn">${session.idx + 1 >= total ? '查看结果' : '下一题'}</button>
        </div>
      ` : ''}
    </div>`;

  if (!answered) {
    $('quizArea').querySelectorAll('.option').forEach((btn) => {
      btn.addEventListener('click', () => {
        const opt = btn.dataset.opt;
        session.answers[session.idx] = opt;
        recordAnswer(q, opt);
        renderQuestion();
      });
    });
  } else {
    $('nextBtn').addEventListener('click', () => {
      if (session.idx + 1 >= total) finishQuiz();
      else {
        session.idx += 1;
        renderQuestion();
      }
    });
  }
}

function recordAnswer(q, opt) {
  const st = state.qStats[q.id] || { right: 0, wrong: 0 };
  const ok = opt === q.answer;
  if (ok) {
    st.right += 1;
    state.wrongIds = state.wrongIds.filter((id) => id !== q.id);
  } else {
    st.wrong += 1;
    if (!state.wrongIds.includes(q.id)) state.wrongIds.push(q.id);
  }
  state.qStats[q.id] = st;
  state.history.push({ id: q.id, chapter: q.chapter, ok, at: Date.now() });
  if (state.history.length > 500) state.history = state.history.slice(-500);
  save();
}

function finishQuiz() {
  stopTimer();
  const total = session.list.length;
  const right = session.answers.filter((a, i) => a === session.list[i].answer).length;
  const sec = Math.floor((Date.now() - session.startedAt) / 1000);
  $('quizArea').classList.add('hidden');
  $('quizResult').classList.remove('hidden');
  $('quizResult').innerHTML = `
    <div class="card">
      <h2>练习完成</h2>
      <div class="stat-grid">
        <div class="stat"><div class="k">题量</div><div class="v">${total}</div></div>
        <div class="stat"><div class="k">正确</div><div class="v">${right}</div></div>
        <div class="stat"><div class="k">正确率</div><div class="v">${Math.round((right / total) * 100)}%</div></div>
        <div class="stat"><div class="k">用时</div><div class="v sm">${Math.floor(sec / 60)}分${sec % 60}秒</div></div>
      </div>
      <div class="row mt-16">
        <button class="btn primary" id="againBtn">再练一轮</button>
        <button class="btn" id="toWrongBtn">去看错题</button>
      </div>
    </div>`;
  $('againBtn').addEventListener('click', () => $('startBtn').click());
  $('toWrongBtn').addEventListener('click', () => {
    document.querySelector('[data-tab="wrong"]').click();
  });
}

/* ---------- wrong / stats / bank ---------- */
function renderWrong() {
  const list = state.bank.filter((q) => state.wrongIds.includes(q.id));
  $('wrongCount').textContent = `${list.length} 题`;
  if (!list.length) {
    $('wrongList').innerHTML = '<div class="empty">暂无错题，继续保持</div>';
    return;
  }
  $('wrongList').innerHTML = list.map((q) => {
    const st = state.qStats[q.id] || {};
    return `<div class="list-item">
      <div class="row spread mb-8">
        <span class="tag">${escapeHtml(q.chapter)}</span>
        <span class="muted mono">答对 ${st.right || 0} / 答错 ${st.wrong || 0}</span>
      </div>
      <div style="font-weight:600">${escapeHtml(q.stem)}</div>
      <div class="muted mt-8">正确答案：${q.answer} · ${escapeHtml(q.options[q.answer.charCodeAt(0) - 65] || '')}</div>
      ${q.explain ? `<div class="muted mt-8">${escapeHtml(q.explain)}</div>` : ''}
      <div class="row mt-12">
        <button class="btn sm" data-remove="${q.id}">移出错题</button>
      </div>
    </div>`;
  }).join('');
  $('wrongList').querySelectorAll('[data-remove]').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.wrongIds = state.wrongIds.filter((id) => id !== btn.dataset.remove);
      save();
      renderWrong();
      toast('已移出错题');
    });
  });
}

function renderStats() {
  $('sTotal').textContent = state.bank.length;
  const practiced = Object.keys(state.qStats).length;
  $('sPracticed').textContent = practiced;
  let right = 0, wrong = 0;
  Object.values(state.qStats).forEach((s) => { right += s.right; wrong += s.wrong; });
  const totalAns = right + wrong;
  $('sAcc').textContent = totalAns ? Math.round((right / totalAns) * 100) + '%' : '—';
  $('sWrong').textContent = state.wrongIds.length;

  const byChapter = {};
  state.bank.forEach((q) => {
    if (!byChapter[q.chapter]) byChapter[q.chapter] = { total: 0, right: 0, wrong: 0 };
    byChapter[q.chapter].total += 1;
    const st = state.qStats[q.id];
    if (st) {
      byChapter[q.chapter].right += st.right;
      byChapter[q.chapter].wrong += st.wrong;
    }
  });
  const rows = Object.entries(byChapter).map(([c, v]) => {
    const ans = v.right + v.wrong;
    const acc = ans ? Math.round((v.right / ans) * 100) : null;
    return `<div class="list-item">
      <div class="row spread mb-8">
        <strong>${escapeHtml(c)}</strong>
        <span class="muted">${acc === null ? '未练习' : '正确率 ' + acc + '%'}</span>
      </div>
      <div class="progress"><span style="width:${acc || 0}%"></span></div>
      <div class="muted mt-8">共 ${v.total} 题 · 练习 ${ans} 次</div>
    </div>`;
  }).join('');
  $('chapterStats').innerHTML = rows || '<div class="empty">暂无数据</div>';
}

function renderBank() {
  if (!state.bank.length) {
    $('bankList').innerHTML = '<div class="empty">题库为空，请到「导入」页添加</div>';
    return;
  }
  $('bankList').innerHTML = state.bank.map((q, idx) => `
    <div class="list-item">
      <div class="row spread mb-8">
        <span class="tag">${escapeHtml(q.chapter)}</span>
        <button class="btn sm danger" data-del="${q.id}">删除</button>
      </div>
      <div style="font-weight:600">${escapeHtml(q.stem)}</div>
      <div class="muted mt-8">答案 ${q.answer}</div>
    </div>`).join('');
  $('bankList').querySelectorAll('[data-del]').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.bank = state.bank.filter((q) => q.id !== btn.dataset.del);
      state.wrongIds = state.wrongIds.filter((id) => id !== btn.dataset.del);
      delete state.qStats[btn.dataset.del];
      save();
      renderBank();
      refreshChapters();
      toast('已删除');
    });
  });
}

$('exportBank').addEventListener('click', () => {
  const blob = new Blob([JSON.stringify(state.bank, null, 2)], { type: 'application/json' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = '题库.json';
  a.click();
  URL.revokeObjectURL(a.href);
});

$('clearBank').addEventListener('click', () => {
  if (!confirm('确定清空题库与错题？')) return;
  state = { bank: [], wrongIds: [], history: [], qStats: {} };
  save();
  refreshChapters();
  renderBank();
  toast('题库已清空');
});

refreshChapters();
