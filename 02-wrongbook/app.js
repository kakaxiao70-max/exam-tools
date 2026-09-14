/* 02 考研错题本 */
const KEY = 'exam_wrongbook';
const $ = (id) => document.getElementById(id);
const toast = (msg) => {
  const el = $('toast');
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.remove('show'), 1800);
};

function load() {
  try {
    const s = JSON.parse(localStorage.getItem(KEY) || 'null');
    if (s && Array.isArray(s.items)) return s;
  } catch (_) {}
  return { items: sampleItems(), nextId: 3 };
}

function sampleItems() {
  return [
    {
      id: 1,
      subject: '政治',
      stem: '实践是检验真理的唯一标准，这是因为实践具有（　）。',
      options: ['A. 客观物质性', 'B. 自觉能动性', 'C. 直接现实性', 'D. 社会历史性'],
      answer: 'C',
      wrong: 'A',
      tags: ['马原', '认识论'],
      note: '直接现实性指实践能把观念变成现实，因此能检验认识是否正确。A/D 也是实践特点，但不是"唯一标准"的原因。',
      status: 'open',
      createdAt: Date.now() - 86400000 * 2,
      reviewAt: Date.now() - 86400000,
      reviewCount: 1,
    },
    {
      id: 2,
      subject: '数学二',
      stem: '设 f(x)=x^2，则 f(x) 在 x=0 处的导数为（　）。',
      options: ['A. 0', 'B. 1', 'C. 2', 'D. 不存在'],
      answer: 'A',
      wrong: 'C',
      tags: ['导数', '基础计算'],
      note: "f'(x)=2x，f'(0)=0。把导函数在 0 点的值和系数搞混了。",
      status: 'open',
      createdAt: Date.now() - 86400000,
      reviewAt: Date.now(),
      reviewCount: 0,
    },
  ];
}

let state = load();

function save() {
  localStorage.setItem(KEY, JSON.stringify(state));
}

/* tabs */
$('tabs').addEventListener('click', (e) => {
  const btn = e.target.closest('button[data-tab]');
  if (!btn) return;
  document.querySelectorAll('#tabs button').forEach((b) => b.classList.remove('active'));
  btn.classList.add('active');
  ['list', 'add', 'paper'].forEach((t) => $('tab-' + t).classList.toggle('hidden', t !== btn.dataset.tab));
  if (btn.dataset.tab === 'list') renderList();
  if (btn.dataset.tab === 'paper') renderPaperSelects();
});

function allSubjects() {
  return [...new Set(state.items.map((i) => i.subject).filter(Boolean))];
}

function allTags() {
  const set = new Set();
  state.items.forEach((i) => (i.tags || []).forEach((t) => set.add(t)));
  return [...set];
}

function renderFilters() {
  const subj = $('subjectFilter');
  const tag = $('tagFilter');
  const keepS = subj.value;
  const keepT = tag.value;
  subj.innerHTML = '<option value="">全部科目</option>' + allSubjects().map((s) => `<option>${escapeHtml(s)}</option>`).join('');
  tag.innerHTML = '<option value="">全部标签</option>' + allTags().map((s) => `<option>${escapeHtml(s)}</option>`).join('');
  subj.value = keepS;
  tag.value = keepT;
}

function renderList() {
  renderFilters();
  const q = $('search').value.trim().toLowerCase();
  const subject = $('subjectFilter').value;
  const tag = $('tagFilter').value;
  const status = $('statusFilter').value;

  let items = state.items.slice().sort((a, b) => b.createdAt - a.createdAt);
  if (subject) items = items.filter((i) => i.subject === subject);
  if (tag) items = items.filter((i) => (i.tags || []).includes(tag));
  if (status) items = items.filter((i) => i.status === status);
  if (q) {
    items = items.filter((i) =>
      (i.stem + ' ' + (i.note || '') + ' ' + (i.tags || []).join(' ')).toLowerCase().includes(q)
    );
  }

  if (!items.length) {
    $('list').innerHTML = '<div class="empty">没有匹配的错题</div>';
    return;
  }

  $('list').innerHTML = items.map((i) => `
    <div class="list-item wrong-card ${i.status === 'done' ? 'done' : ''}" data-id="${i.id}">
      <div class="row spread mb-8">
        <div class="row tight">
          <span class="badge info">${escapeHtml(i.subject || '未分类')}</span>
          ${(i.tags || []).map((t) => `<span class="tag">${escapeHtml(t)}</span>`).join('')}
          <span class="badge ${i.status === 'done' ? 'ok' : 'warn'}">${i.status === 'done' ? '已掌握' : '待复习'}</span>
        </div>
        <span class="muted mono">${formatDate(i.createdAt)}</span>
      </div>
      <div style="font-weight:650;line-height:1.55">${escapeHtml(i.stem)}</div>
      ${i.options && i.options.length ? `<div class="muted mt-8">${i.options.map(escapeHtml).join('<br>')}</div>` : ''}
      <div class="mt-8 row tight">
        <span class="badge ok">正确 ${escapeHtml(i.answer || '—')}</span>
        <span class="badge bad">我选 ${escapeHtml(i.wrong || '—')}</span>
        <span class="muted">复习 ${i.reviewCount || 0} 次</span>
      </div>
      ${i.note ? `<div class="muted mt-8">${escapeHtml(i.note)}</div>` : ''}
      <div class="row mt-12">
        <button class="btn sm" data-toggle="${i.id}">${i.status === 'done' ? '标为待复习' : '标为已掌握'}</button>
        <button class="btn sm" data-edit="${i.id}">编辑</button>
        <button class="btn sm danger" data-del="${i.id}">删除</button>
      </div>
    </div>`).join('');

  $('list').querySelectorAll('[data-toggle]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const item = state.items.find((x) => x.id === +btn.dataset.toggle);
      item.status = item.status === 'done' ? 'open' : 'done';
      item.reviewCount = (item.reviewCount || 0) + 1;
      item.reviewAt = Date.now();
      save();
      renderList();
    });
  });
  $('list').querySelectorAll('[data-del]').forEach((btn) => {
    btn.addEventListener('click', () => {
      if (!confirm('删除这道错题？')) return;
      state.items = state.items.filter((x) => x.id !== +btn.dataset.del);
      save();
      renderList();
      toast('已删除');
    });
  });
  $('list').querySelectorAll('[data-edit]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const item = state.items.find((x) => x.id === +btn.dataset.edit);
      editItem = item;
      $('fSubject').value = item.subject || '';
      $('fStem').value = item.stem || '';
      $('fOpts').value = (item.options || []).join('\n');
      $('fAnswer').value = item.answer || '';
      $('fWrong').value = item.wrong || '';
      $('fTags').value = (item.tags || []).join(',');
      $('fNote').value = item.note || '';
      document.querySelector('[data-tab="add"]').click();
      $('saveBtn').textContent = '更新错题';
    });
  });
}

let editItem = null;

['search', 'subjectFilter', 'tagFilter', 'statusFilter'].forEach((id) => {
  $(id).addEventListener('input', renderList);
  $(id).addEventListener('change', renderList);
});

function collectForm() {
  const opts = $('fOpts').value.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
  return {
    subject: $('fSubject').value.trim() || '未分类',
    stem: $('fStem').value.trim(),
    options: opts,
    answer: $('fAnswer').value.trim(),
    wrong: $('fWrong').value.trim(),
    tags: $('fTags').value.split(/[,，、]/).map((s) => s.trim()).filter(Boolean),
    note: $('fNote').value.trim(),
  };
}

function resetForm() {
  ['fSubject', 'fStem', 'fOpts', 'fAnswer', 'fWrong', 'fTags', 'fNote'].forEach((id) => {
    $(id).value = id === 'fSubject' ? '政治' : '';
  });
  editItem = null;
  $('saveBtn').textContent = '保存错题';
}

function doSave(keepOpen) {
  const data = collectForm();
  if (!data.stem) {
    toast('请填写题干');
    return;
  }
  if (editItem) {
    Object.assign(editItem, data);
    toast('已更新');
  } else {
    state.items.push({
      id: state.nextId++,
      ...data,
      status: 'open',
      createdAt: Date.now(),
      reviewAt: Date.now(),
      reviewCount: 0,
    });
    toast('已保存');
  }
  save();
  if (!keepOpen) {
    resetForm();
    document.querySelector('[data-tab="list"]').click();
  } else {
    const subj = $('fSubject').value;
    resetForm();
    $('fSubject').value = subj;
  }
}

$('saveBtn').addEventListener('click', () => doSave(false));
$('saveKeepBtn').addEventListener('click', () => doSave(true));

/* paper */
function renderPaperSelects() {
  const sel = $('pSubject');
  const keep = sel.value;
  sel.innerHTML = '<option value="">全部</option>' + allSubjects().map((s) => `<option>${escapeHtml(s)}</option>`).join('');
  sel.value = keep;
}

function sample(list, n) {
  const a = list.slice();
  for (let i = a.length - 1; i > 0; i--) {
    const j = Math.floor(Math.random() * (i + 1));
    [a[i], a[j]] = [a[j], a[i]];
  }
  return a.slice(0, n);
}

$('genBtn').addEventListener('click', () => {
  const count = parseInt($('pCount').value, 10);
  const subject = $('pSubject').value;
  const tag = $('pTag').value.trim();
  let pool = state.items.filter((i) => i.stem);
  if (subject) pool = pool.filter((i) => i.subject === subject);
  if (tag) pool = pool.filter((i) => (i.tags || []).some((t) => t.includes(tag)));
  if (!pool.length) {
    toast('没有符合条件的错题');
    return;
  }
  const picked = sample(pool, count);
  const title = $('pTitle').value.trim() || '错题强化卷';
  const dateStr = new Date().toLocaleDateString('zh-CN');
  $('printBtn').disabled = false;
  $('paperBox').innerHTML = `
    <div class="paper" id="printPaper">
      <h1>${escapeHtml(title)}</h1>
      <div class="meta">共 ${picked.length} 题 · 生成日期 ${dateStr} · 建议限时完成</div>
      ${picked.map((i, idx) => `
        <div class="item">
          <div class="q">${idx + 1}. ${escapeHtml(i.stem)}</div>
          ${i.options && i.options.length ? `<div class="opts">${i.options.map((o) => escapeHtml(o)).join('<br>')}</div>` : ''}
          <div class="ans">【参考答案】${escapeHtml(i.answer || '—')}${i.note ? ' · ' + escapeHtml(i.note) : ''}</div>
        </div>`).join('')}
      <div class="meta" style="margin-top:24px">—— 本卷由本地错题本自动生成 ——</div>
    </div>`;
  toast(`已生成 ${picked.length} 题试卷`);
});

$('printBtn').addEventListener('click', () => window.print());

function escapeHtml(s) {
  return String(s ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function formatDate(ts) {
  const d = new Date(ts);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

renderList();
