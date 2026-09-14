/* 03 行测专项训练 */
const KEY = 'exam_xingce';
const MODULES = [
  { id: 'verbal', name: '言语理解' },
  { id: 'judge', name: '判断推理' },
  { id: 'math', name: '数量关系' },
  { id: 'data', name: '资料分析' },
  { id: 'sense', name: '常识判断' },
];

const $ = (id) => document.getElementById(id);
const toast = (msg) => {
  const el = $('toast');
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.remove('show'), 1800);
};

function defaultBank() {
  const q = (mod, stem, options, answer, explain) => ({
    id: `${mod}_${Math.random().toString(36).slice(2, 8)}`,
    mod, stem, options, answer, explain,
  });
  return [
    q('verbal', '依次填入划横线处最恰当的一组词语是：科学研究需要____的态度，不能____。', ['严谨 / 急功近利', '随便 / 认真', '大胆 / 小心', '保守 / 开放'], 'A', '与"科学研究"搭配，严谨对急功近利。'),
    q('verbal', '"千里之行，始于足下"强调的是（　）。', ['积累的重要性', '目标的远大', '方法的巧妙', '环境的决定'], 'A', '强调从基础做起、重视积累。'),
    q('verbal', '下列语句中没有语病的一项是（　）。', ['通过这次活动，使我提高了认识。', '他那认真负责的态度值得学习。', '我们要防止今后不再发生类似问题。', '他的家乡是江苏人。'], 'B', 'A 主语残缺；C 否定不当；D 搭配不当。'),
    q('judge', '所有聪明人都爱学习，小明爱学习，所以小明聪明。上述推理（　）。', ['正确', '错误，肯定后件', '错误，否定前件', '无法判断'], 'B', '爱学习 ← 聪明；不能由后件推前件。'),
    q('judge', '定义判断：行政确认是指行政主体依法对有关法律事实进行甄别，给予确定、认可并予以宣告的行为。下列属于行政确认的是（　）。', ['交警对交通事故责任的认定', '工商局吊销营业执照', '公安局逮捕犯罪嫌疑人', '税务局征收税款'], 'A', '交通事故责任认定是对法律事实的甄别确认。'),
    q('judge', '图形推理常用规律不包括（　）。', ['对称', '旋转', '笔画数', '作者心情'], 'D', '作者心情不是客观规律。'),
    q('math', '一件商品先提价 10%，再降价 10%，现价与原价相比（　）。', ['相等', '高 1%', '低 1%', '低 2%'], 'C', '1.1×0.9=0.99，低 1%。'),
    q('math', '甲 5 天完成的工作，乙需要 8 天，两人合作需（　）天。', ['40/13', '13/40', '6.5', '3'], 'A', '1/(1/5+1/8)=40/13。'),
    q('math', '一个班 50 人，会英语 30，会日语 20，两样都会 10，则两样都不会的有（　）人。', ['10', '0', '20', '5'], 'A', '30+20-10=40，50-40=10。'),
    q('data', '资料分析：2023 年某市 GDP 为 2000 亿元，同比增长 5%，则 2022 年 GDP 约为（　）亿元。', ['1900', '1904.8', '2100', '1800'], 'B', '2000/1.05≈1904.8。'),
    q('data', '增长量 = 增长率 ×（　）。', ['现期值', '基期值', '两者均值', '与基现无关'], 'B', '增长量 = 基期值 × 增长率（近似用现期有时也可，严格是基期）。'),
    q('data', '比重上升说明（　）。', ['部分增速高于整体', '部分增速低于整体', '部分增量为负', '整体增速为零'], 'A', '部分增速 > 整体增速时比重上升。'),
    q('sense', '我国现行宪法是（　）年宪法。', ['1954', '1975', '1978', '1982'], 'D', '现行宪法为 1982 年宪法，后经多次修正。'),
    q('sense', '下列属于我国内海的是（　）。', ['渤海', '黄海', '东海', '南海'], 'A', '渤海为我国内海。'),
    q('sense', '"二十四节气"中，表示春季开始的是（　）。', ['立春', '雨水', '春分', '清明'], 'A', '立春标志着春季开始。'),
  ];
}

function load() {
  try {
    const s = JSON.parse(localStorage.getItem(KEY) || 'null');
    if (s) {
      return {
        bank: s.bank?.length ? s.bank : defaultBank(),
        stats: s.stats || {},
        session: s.session || null,
        notes: s.notes || [],
        history: s.history || [],
      };
    }
  } catch (_) {}
  return { bank: defaultBank(), stats: {}, session: null, notes: [], history: [] };
}

let state = load();
function save() { localStorage.setItem(KEY, JSON.stringify(state)); }

/* tabs */
$('tabs').addEventListener('click', (e) => {
  const btn = e.target.closest('button[data-tab]');
  if (!btn) return;
  document.querySelectorAll('#tabs button').forEach((b) => b.classList.remove('active'));
  btn.classList.add('active');
  const t = btn.dataset.tab;
  ['home', 'practice', 'weak', 'note'].forEach((x) => $('tab-' + x).classList.toggle('hidden', x !== t));
  if (t === 'home') renderHome();
  if (t === 'weak') renderWeak();
  if (t === 'note') renderNotes();
  if (t === 'practice' && !state.session) {
    $('practiceArea').innerHTML = '<div class="card"><div class="empty">当前没有进行中的练习，去「模块」开始</div></div>';
  }
});

function renderHome() {
  $('moduleChips').innerHTML = MODULES.map((m) => {
    const st = state.stats[m.id] || { right: 0, wrong: 0 };
    const ans = st.right + st.wrong;
    const acc = ans ? Math.round((st.right / ans) * 100) : null;
    return `<button class="chip" data-mod="${m.id}">
      <div style="font-weight:700;margin-bottom:4px">${m.name}</div>
      <div class="muted" style="font-size:11px">${acc === null ? '未练' : acc + '%'}</div>
    </button>`;
  }).join('');
  $('moduleChips').querySelectorAll('[data-mod]').forEach((btn) => {
    btn.addEventListener('click', () => startSession(btn.dataset.mod));
  });

  if (state.session) {
    const m = MODULES.find((x) => x.id === state.session.mod);
    $('resumeCard').classList.remove('hidden');
    $('resumeCard').innerHTML = `
      <div class="row spread">
        <div>
          <strong>断点续练</strong>
          <div class="muted mt-8">${m?.name || state.session.mod} · 第 ${state.session.idx + 1}/${state.session.list.length} 题</div>
        </div>
        <div class="row tight">
          <button class="btn primary sm" id="resumeBtn">继续</button>
          <button class="btn sm danger" id="dropBtn">放弃</button>
        </div>
      </div>`;
    $('resumeBtn').addEventListener('click', () => {
      document.querySelector('[data-tab="practice"]').click();
      renderPractice();
    });
    $('dropBtn').addEventListener('click', () => {
      state.session = null;
      save();
      renderHome();
      toast('已放弃本次练习');
    });
  } else {
    $('resumeCard').classList.add('hidden');
    $('resumeCard').innerHTML = '';
  }
}

function shuffle(arr) {
  const a = arr.slice();
  for (let i = a.length - 1; i > 0; i--) {
    const j = Math.floor(Math.random() * (i + 1));
    [a[i], a[j]] = [a[j], a[i]];
  }
  return a;
}

function startSession(mod) {
  const pool = state.bank.filter((q) => q.mod === mod);
  if (!pool.length) {
    toast('该模块暂无题目');
    return;
  }
  state.session = {
    mod,
    list: shuffle(pool).slice(0, Math.min(8, pool.length)),
    idx: 0,
    answers: [],
    startedAt: Date.now(),
  };
  save();
  document.querySelector('[data-tab="practice"]').click();
  renderPractice();
}

function renderPractice() {
  const s = state.session;
  if (!s) {
    $('practiceArea').innerHTML = '<div class="card"><div class="empty">没有进行中的练习</div></div>';
    return;
  }
  const q = s.list[s.idx];
  const modName = MODULES.find((m) => m.id === s.mod)?.name || s.mod;
  const current = s.answers[s.idx];
  const letters = ['A', 'B', 'C', 'D', 'E'];
  const elapsed = Math.floor((Date.now() - s.startedAt) / 1000);

  $('practiceArea').innerHTML = `
    <div class="card">
      <div class="row spread mb-12">
        <span class="badge info">${modName}</span>
        <span class="muted mono">${s.idx + 1}/${s.list.length} · ${Math.floor(elapsed/60)}:${String(elapsed%60).padStart(2,'0')}</span>
      </div>
      <div class="progress mb-12"><span style="width:${(s.idx / s.list.length) * 100}%"></span></div>
      <div style="font-size:16px;font-weight:650;line-height:1.6">${escapeHtml(q.stem)}</div>
      <div class="option-list">
        ${q.options.map((opt, i) => {
          const key = letters[i];
          let cls = 'option';
          if (current) {
            if (key === q.answer) cls += ' correct';
            else if (key === current.answer) cls += ' wrong';
          } else if (current === key) cls += ' selected';
          if (current && current.uncertain && key === current.answer) cls += ' uncertain';
          const sel = current && (current === key || current.answer === key);
          if (!current && false) cls += ' selected';
          return `<button class="${cls}" data-opt="${key}" ${current ? 'disabled' : ''}>
            <span class="key">${key}</span><span>${escapeHtml(opt)}</span>
          </button>`;
        }).join('')}
      </div>
      ${current ? `
        <div class="row mt-12">
          <button class="btn sm ${current.uncertain ? 'primary' : ''}" id="uncBtn">${current.uncertain ? '已标记不确定' : '标记不确定'}</button>
          <button class="btn sm" id="noteBtn">收藏/笔记</button>
        </div>
        <div class="list-item mt-12" style="background:${current.answer === q.answer ? 'var(--success-soft)' : 'var(--danger-soft)'};border:0">
          <div class="row tight mb-8">
            <span class="badge ${current.answer === q.answer ? 'ok' : 'bad'}">${current.answer === q.answer ? '正确' : '错误'}</span>
            <span class="muted">正确 ${q.answer} · 你选 ${current.answer}${current.uncertain ? ' · 不确定' : ''}</span>
          </div>
          ${q.explain ? `<div class="muted">${escapeHtml(q.explain)}</div>` : ''}
        </div>
        <div class="row mt-12">
          <button class="btn primary" id="nextQ">${s.idx + 1 >= s.list.length ? '完成本轮' : '下一题'}</button>
        </div>
      ` : ''}
    </div>`;

  if (!current) {
    $('practiceArea').querySelectorAll('.option').forEach((btn) => {
      btn.addEventListener('click', () => {
        const key = btn.dataset.opt;
        const ok = key === q.answer;
        s.answers[s.idx] = { answer: key, uncertain: false };
        state.stats[s.mod] = state.stats[s.mod] || { right: 0, wrong: 0 };
        if (ok) state.stats[s.mod].right += 1;
        else state.stats[s.mod].wrong += 1;
        state.history.push({ mod: s.mod, ok, at: Date.now(), uncertain: false });
        if (state.history.length > 300) state.history = state.history.slice(-300);
        save();
        renderPractice();
      });
    });
  } else {
    $('uncBtn').addEventListener('click', () => {
      current.uncertain = !current.uncertain;
      save();
      renderPractice();
      toast(current.uncertain ? '已标记不确定' : '已取消标记');
    });
    $('noteBtn').addEventListener('click', () => {
      const note = prompt('添加笔记/收藏原因：', q.explain || '');
      if (note == null) return;
      state.notes.unshift({
        id: Date.now(),
        mod: s.mod,
        stem: q.stem,
        answer: q.answer,
        explain: q.explain,
        note,
        at: Date.now(),
      });
      save();
      toast('已加入收藏');
    });
    $('nextQ').addEventListener('click', () => {
      if (s.idx + 1 >= s.list.length) {
        const right = s.answers.filter((a, i) => a && a.answer === s.list[i].answer).length;
        state.session = null;
        save();
        $('practiceArea').innerHTML = `
          <div class="card">
            <h2>本轮完成</h2>
            <div class="stat-grid">
              <div class="stat"><div class="k">题量</div><div class="v">${s.list.length}</div></div>
              <div class="stat"><div class="k">正确</div><div class="v">${right}</div></div>
              <div class="stat"><div class="k">正确率</div><div class="v">${Math.round(right/s.list.length*100)}%</div></div>
            </div>
            <div class="row mt-16">
              <button class="btn primary" id="againMod">再来一轮</button>
              <button class="btn" id="backMod">回到模块</button>
            </div>
          </div>`;
        $('againMod').addEventListener('click', () => startSession(s.mod));
        $('backMod').addEventListener('click', () => document.querySelector('[data-tab="home"]').click());
      } else {
        s.idx += 1;
        save();
        renderPractice();
      }
    });
  }
}

function renderWeak() {
  const rows = MODULES.map((m) => {
    const st = state.stats[m.id] || { right: 0, wrong: 0 };
    const ans = st.right + st.wrong;
    const acc = ans ? Math.round((st.right / ans) * 100) : 0;
    return { ...m, ...st, ans, acc };
  }).sort((a, b) => a.acc - b.acc);

  $('weakChart').innerHTML = rows.map((r) => `
    <div class="bar-row">
      <span>${r.name}</span>
      <div class="bar"><span style="width:${r.acc}%"></span></div>
      <span class="mono">${r.ans ? r.acc + '%' : '—'}</span>
    </div>
    <div class="muted" style="margin:-4px 0 10px 72px;font-size:11px">对 ${r.right} / 错 ${r.wrong}${r.ans && r.acc < 60 ? ' · 建议重点补' : ''}</div>
  `).join('');

  const recent = state.history.slice(-12).reverse();
  $('recentList').innerHTML = recent.length
    ? recent.map((h) => {
        const name = MODULES.find((m) => m.id === h.mod)?.name || h.mod;
        return `<div class="list-item row spread">
          <span class="tag">${name}</span>
          <span class="badge ${h.ok ? 'ok' : 'bad'}">${h.ok ? '对' : '错'}${h.uncertain ? ' · 不确定' : ''}</span>
          <span class="muted mono">${new Date(h.at).toLocaleString('zh-CN')}</span>
        </div>`;
      }).join('')
    : '<div class="empty">暂无记录</div>';
}

function renderNotes() {
  $('noteCount').textContent = state.notes.length;
  if (!state.notes.length) {
    $('noteList').innerHTML = '<div class="empty">练习中可点「收藏/笔记」</div>';
    return;
  }
  const nameOf = (id) => MODULES.find((m) => m.id === id)?.name || id;
  $('noteList').innerHTML = state.notes.map((n) => `
    <div class="list-item">
      <div class="row spread mb-8">
        <span class="tag">${nameOf(n.mod)}</span>
        <button class="btn sm danger" data-del="${n.id}">删除</button>
      </div>
      <div style="font-weight:600">${escapeHtml(n.stem)}</div>
      <div class="muted mt-8">答案 ${escapeHtml(n.answer)}${n.explain ? ' · ' + escapeHtml(n.explain) : ''}</div>
      ${n.note ? `<div class="mt-8" style="font-size:13px">笔记：${escapeHtml(n.note)}</div>` : ''}
    </div>`).join('');
  $('noteList').querySelectorAll('[data-del]').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.notes = state.notes.filter((n) => n.id !== +btn.dataset.del);
      save();
      renderNotes();
    });
  });
}

function escapeHtml(s) {
  return String(s ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

renderHome();
if (state.session) renderPractice();
