/* 08 时政热点拆解 */
const KEY = 'exam_shizheng';
const DIMS = [
  { key: 'politics', name: '政治', cls: 'info' },
  { key: 'economy', name: '经济', cls: 'teal' },
  { key: 'society', name: '社会', cls: 'warn' },
  { key: 'culture', name: '文化', cls: 'bad' },
  { key: 'eco', name: '生态', cls: 'ok' },
];

const $ = (id) => document.getElementById(id);
const toast = (msg) => {
  const el = $('toast');
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.remove('show'), 1800);
};

function sample() {
  return [
    {
      id: 'h1',
      title: '发展新质生产力',
      date: '2024-03-01',
      source: '全国两会 / 新华社',
      summary: '新质生产力是创新起主导作用，摆脱传统经济增长方式、生产力发展路径，具有高科技、高效能、高质量特征，符合新发展理念的先进生产力质态。',
      dims: {
        politics: '坚持和加强党的全面领导，发挥新型举国体制优势，完善科技创新治理体系。',
        economy: '以科技创新推动产业创新，培育新兴产业与未来产业，改造提升传统产业。',
        society: '带动高质量就业，提升劳动者技能，促进收入分配与共同富裕。',
        culture: '弘扬科学家精神、工匠精神，营造鼓励创新、宽容失败的社会氛围。',
        eco: '绿色是新质生产力的底色，推动发展方式绿色低碳转型。',
      },
      angles: [
        '选择题：新质生产力的核心要素是科技创新。',
        '申论：如何以科技创新引领现代化产业体系建设？',
        '面试：地方如何因地制宜发展新质生产力？',
      ],
      phrases: ['科技创新是发展新质生产力的核心要素', '因地制宜发展新质生产力'],
      tags: ['新质生产力', '高质量发展', '科技创新'],
      createdAt: Date.now(),
    },
  ];
}

function load() {
  try {
    const s = JSON.parse(localStorage.getItem(KEY) || 'null');
    if (s && Array.isArray(s.items)) return s;
  } catch (_) {}
  return { items: sample(), nextId: 2, filterDim: '' };
}

let state = load();
function save() { localStorage.setItem(KEY, JSON.stringify(state)); }
let editId = null;
let q = '';

$('tabs').addEventListener('click', (e) => {
  const btn = e.target.closest('button[data-tab]');
  if (!btn) return;
  document.querySelectorAll('#tabs button').forEach((b) => b.classList.remove('active'));
  btn.classList.add('active');
  ['list', 'add'].forEach((t) => $('tab-' + t).classList.toggle('hidden', t !== btn.dataset.tab));
  if (btn.dataset.tab === 'list') renderList();
  if (btn.dataset.tab === 'add' && !editId) resetForm();
});

function today() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

function renderChips() {
  $('dimChips').innerHTML = `<button class="chip ${!state.filterDim ? 'active' : ''}" data-dim="">全部</button>` +
    DIMS.map((d) => `<button class="chip ${state.filterDim === d.key ? 'active' : ''}" data-dim="${d.key}">${d.name}</button>`).join('');
  $('dimChips').querySelectorAll('[data-dim]').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.filterDim = btn.dataset.dim;
      save();
      renderList();
    });
  });
}

function renderList() {
  renderChips();
  let items = state.items.slice().sort((a, b) => (b.date || '').localeCompare(a.date || '') || b.createdAt - a.createdAt);
  if (q) {
    const s = q.toLowerCase();
    items = items.filter((i) =>
      (i.title + i.summary + (i.tags || []).join(' ') + (i.phrases || []).join(' ')).toLowerCase().includes(s)
    );
  }
  if (state.filterDim) {
    items = items.filter((i) => (i.dims?.[state.filterDim] || '').trim());
  }

  if (!items.length) {
    $('hotList').innerHTML = '<div class="empty">暂无热点，去「录入拆解」添加</div>';
    return;
  }

  $('hotList').innerHTML = items.map((i) => `
    <div class="list-item hot-item" data-id="${i.id}">
      <div class="row spread mb-8">
        <strong style="font-size:15px">${escapeHtml(i.title)}</strong>
        <span class="muted mono">${escapeHtml(i.date || '')}</span>
      </div>
      <div class="muted">${escapeHtml(i.summary || '')}</div>
      <div class="row mt-8">
        ${(i.tags || []).map((t) => `<span class="tag">${escapeHtml(t)}</span>`).join('')}
        ${DIMS.map((d) => (i.dims?.[d.key] ? `<span class="badge ${d.cls}">${d.name}</span>` : '')).join('')}
      </div>
      <div class="dims-full mt-8 hidden">
        ${DIMS.map((d) => i.dims?.[d.key] ? `
          <div class="dim">
            <h4><span class="badge ${d.cls}">${d.name}</span></h4>
            <div style="font-size:13px;line-height:1.55">${escapeHtml(i.dims[d.key])}</div>
          </div>` : '').join('')}
        ${(i.angles || []).length ? `<div>
          <h4 style="margin:8px 0;font-size:13px">出题角度</h4>
          ${i.angles.map((a) => `<div class="angle mb-8">${escapeHtml(a)}</div>`).join('')}
        </div>` : ''}
        ${(i.phrases || []).length ? `<div>
          <h4 style="margin:8px 0;font-size:13px">可用表述</h4>
          <div class="muted">${i.phrases.map(escapeHtml).join('；')}</div>
        </div>` : ''}
        ${i.source ? `<div class="muted" style="font-size:12px">来源：${escapeHtml(i.source)}</div>` : ''}
      </div>
      <div class="row mt-12">
        <button class="btn sm" data-toggle="${i.id}">展开/收起</button>
        <button class="btn sm" data-edit="${i.id}">编辑</button>
        <button class="btn sm danger" data-del="${i.id}">删除</button>
      </div>
    </div>`).join('');

  $('hotList').querySelectorAll('[data-toggle]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const card = btn.closest('.hot-item');
      const full = card.querySelector('.dims-full');
      full.classList.toggle('hidden');
    });
  });
  $('hotList').querySelectorAll('[data-del]').forEach((btn) => {
    btn.addEventListener('click', () => {
      if (!confirm('删除该热点？')) return;
      state.items = state.items.filter((x) => x.id !== btn.dataset.del);
      save();
      renderList();
    });
  });
  $('hotList').querySelectorAll('[data-edit]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const item = state.items.find((x) => x.id === btn.dataset.edit);
      editId = item.id;
      $('fTitle').value = item.title || '';
      $('fDate').value = item.date || today();
      $('fSource').value = item.source || '';
      $('fSummary').value = item.summary || '';
      $('fPolitics').value = item.dims?.politics || '';
      $('fEconomy').value = item.dims?.economy || '';
      $('fSociety').value = item.dims?.society || '';
      $('fCulture').value = item.dims?.culture || '';
      $('fEco').value = item.dims?.eco || '';
      $('fAngles').value = (item.angles || []).join('\n');
      $('fPhrases').value = (item.phrases || []).join('\n');
      $('fTags').value = (item.tags || []).join(',');
      $('formTitle').textContent = '编辑热点';
      $('saveBtn').textContent = '更新';
      $('cancelBtn').classList.remove('hidden');
      document.querySelector('[data-tab="add"]').click();
      // re-fill after potential reset
      fillEdit(item);
    });
  });
}

function fillEdit(item) {
  $('fTitle').value = item.title || '';
  $('fDate').value = item.date || today();
  $('fSource').value = item.source || '';
  $('fSummary').value = item.summary || '';
  $('fPolitics').value = item.dims?.politics || '';
  $('fEconomy').value = item.dims?.economy || '';
  $('fSociety').value = item.dims?.society || '';
  $('fCulture').value = item.dims?.culture || '';
  $('fEco').value = item.dims?.eco || '';
  $('fAngles').value = (item.angles || []).join('\n');
  $('fPhrases').value = (item.phrases || []).join('\n');
  $('fTags').value = (item.tags || []).join(',');
  $('formTitle').textContent = '编辑热点';
  $('saveBtn').textContent = '更新';
  $('cancelBtn').classList.remove('hidden');
}

function resetForm() {
  if (editId) return;
  ['fTitle', 'fSource', 'fSummary', 'fPolitics', 'fEconomy', 'fSociety', 'fCulture', 'fEco', 'fAngles', 'fPhrases', 'fTags'].forEach((id) => {
    $(id).value = '';
  });
  $('fDate').value = today();
  $('formTitle').textContent = '录入热点';
  $('saveBtn').textContent = '保存';
  $('cancelBtn').classList.add('hidden');
}

$('cancelBtn').addEventListener('click', () => {
  editId = null;
  resetForm();
  document.querySelector('[data-tab="list"]').click();
});

$('search').addEventListener('input', (e) => {
  q = e.target.value.trim();
  renderList();
});

$('saveBtn').addEventListener('click', () => {
  const title = $('fTitle').value.trim();
  if (!title) return toast('请填写标题');
  const data = {
    title,
    date: $('fDate').value,
    source: $('fSource').value.trim(),
    summary: $('fSummary').value.trim(),
    dims: {
      politics: $('fPolitics').value.trim(),
      economy: $('fEconomy').value.trim(),
      society: $('fSociety').value.trim(),
      culture: $('fCulture').value.trim(),
      eco: $('fEco').value.trim(),
    },
    angles: $('fAngles').value.split(/\r?\n/).map((s) => s.trim()).filter(Boolean),
    phrases: $('fPhrases').value.split(/\r?\n/).map((s) => s.trim()).filter(Boolean),
    tags: $('fTags').value.split(/[,，、]/).map((s) => s.trim()).filter(Boolean),
  };
  if (editId) {
    Object.assign(state.items.find((x) => x.id === editId), data);
    editId = null;
    toast('已更新');
  } else {
    state.items.push({ id: 'h' + Date.now(), ...data, createdAt: Date.now() });
    toast('已保存');
  }
  save();
  resetForm();
  document.querySelector('[data-tab="list"]').click();
});

function escapeHtml(s) {
  return String(s ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

renderList();
