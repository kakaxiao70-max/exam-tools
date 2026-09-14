/* 09 申论素材库 */
const KEY = 'exam_shenlun';
const TYPES = ['金句', '案例', '数据', '政策', '对策'];
const THEMES = ['经济发展', '社会治理', '民生保障', '生态文明', '文化自信', '乡村振兴', '科技创新', '青年担当', '其他'];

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
      id: 's1', type: '金句', theme: '经济发展',
      content: '高质量发展是全面建设社会主义现代化国家的首要任务。',
      source: '二十大报告 · 适用于经济发展类开头/论点',
      tags: ['开头', '论点'], starred: true, createdAt: Date.now(),
    },
    {
      id: 's2', type: '金句', theme: '社会治理',
      content: '民之所忧，我必念之；民之所盼，我必行之。',
      source: '适用于民生/群众路线类写作',
      tags: ['民生', '排比'], starred: true, createdAt: Date.now(),
    },
    {
      id: 's3', type: '案例', theme: '科技创新',
      content: '浙江杭州依托数字经济打造“城市大脑”，实现交通治堵、政务服务“一网通办”，成为数字治理样板。',
      source: '适用于数字政府、科技赋能治理',
      tags: ['案例', '数字政府'], starred: false, createdAt: Date.now(),
    },
    {
      id: 's4', type: '数据', theme: '生态文明',
      content: '我国可再生能源装机规模突破13亿千瓦，历史性超过火电，能源绿色低碳转型稳步推进。',
      source: '适用于生态文明、双碳主题的数据论证',
      tags: ['数据', '双碳'], starred: false, createdAt: Date.now(),
    },
    {
      id: 's5', type: '政策', theme: '乡村振兴',
      content: '坚持农业农村优先发展，坚持城乡融合发展，畅通城乡要素流动，扎实推动乡村产业、人才、文化、生态、组织振兴。',
      source: '二十大报告 · 乡村振兴段',
      tags: ['政策', '乡村振兴'], starred: false, createdAt: Date.now(),
    },
    {
      id: 's6', type: '对策', theme: '社会治理',
      content: '完善共建共治共享的社会治理制度，健全城乡社区治理体系，提升社会治理效能，建设人人有责、人人尽责、人人享有的社会治理共同体。',
      source: '适用于基层治理对策题',
      tags: ['对策', '基层治理'], starred: false, createdAt: Date.now(),
    },
    {
      id: 's7', type: '金句', theme: '青年担当',
      content: '青年一代有理想、有本领、有担当，国家就有前途，民族就有希望。',
      source: '适用于青年/结尾升华',
      tags: ['青年', '结尾'], starred: false, createdAt: Date.now(),
    },
  ];
}

function load() {
  try {
    const s = JSON.parse(localStorage.getItem(KEY) || 'null');
    if (s && Array.isArray(s.items)) return s;
  } catch (_) {}
  return { items: sample(), nextId: 8, typeFilter: '', themeFilter: '' };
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
  ['list', 'random', 'add'].forEach((t) => $('tab-' + t).classList.toggle('hidden', t !== btn.dataset.tab));
  if (btn.dataset.tab === 'list') renderList();
  if (btn.dataset.tab === 'random') renderRandomSelects();
  if (btn.dataset.tab === 'add' && !editId) resetForm();
});

function typeCls(type) {
  return ({ 金句: 'teal', 案例: 'info', 数据: 'warn', 政策: 'bad', 对策: 'ok' })[type] || 'teal';
}

function renderChips() {
  $('typeChips').innerHTML = `<button class="chip ${!state.typeFilter ? 'active' : ''}" data-type="">全部类型</button>` +
    TYPES.map((t) => `<button class="chip ${state.typeFilter === t ? 'active' : ''}" data-type="${t}">${t}</button>`).join('');
  $('themeChips').innerHTML = `<button class="chip ${!state.themeFilter ? 'active' : ''}" data-theme="">全部主题</button>` +
    [...new Set(state.items.map((i) => i.theme))].filter(Boolean).map((t) =>
      `<button class="chip ${state.themeFilter === t ? 'active' : ''}" data-theme="${escapeHtml(t)}">${escapeHtml(t)}</button>`
    ).join('');

  $('typeChips').querySelectorAll('[data-type]').forEach((b) => {
    b.addEventListener('click', () => { state.typeFilter = b.dataset.type; save(); renderList(); });
  });
  $('themeChips').querySelectorAll('[data-theme]').forEach((b) => {
    b.addEventListener('click', () => { state.themeFilter = b.dataset.theme; save(); renderList(); });
  });
}

function filtered() {
  let items = state.items.slice().sort((a, b) => (b.starred - a.starred) || (b.createdAt - a.createdAt));
  if (state.typeFilter) items = items.filter((i) => i.type === state.typeFilter);
  if (state.themeFilter) items = items.filter((i) => i.theme === state.themeFilter);
  if (q) {
    const s = q.toLowerCase();
    items = items.filter((i) =>
      (i.content + i.source + i.theme + (i.tags || []).join(' ')).toLowerCase().includes(s)
    );
  }
  return items;
}

function renderList() {
  renderChips();
  const items = filtered();
  if (!items.length) {
    $('matList').innerHTML = '<div class="empty">没有匹配的素材</div>';
    return;
  }
  $('matList').innerHTML = items.map((i) => `
    <div class="list-item">
      <div class="row spread mb-8">
        <div class="row tight">
          <span class="badge ${typeCls(i.type)} type-badge">${i.type}</span>
          <span class="tag">${escapeHtml(i.theme || '其他')}</span>
          ${(i.tags || []).map((t) => `<span class="tag">${escapeHtml(t)}</span>`).join('')}
        </div>
        <button class="btn sm ${i.starred ? 'primary' : ''}" data-star="${i.id}">${i.starred ? '已收藏' : '收藏'}</button>
      </div>
      <div class="quote">${escapeHtml(i.content)}</div>
      ${i.source ? `<div class="muted mt-8">${escapeHtml(i.source)}</div>` : ''}
      <div class="row mt-12">
        <button class="btn sm" data-copy="${i.id}">复制</button>
        <button class="btn sm" data-edit="${i.id}">编辑</button>
        <button class="btn sm danger" data-del="${i.id}">删除</button>
      </div>
    </div>`).join('');

  $('matList').querySelectorAll('[data-star]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const item = state.items.find((x) => x.id === btn.dataset.star);
      item.starred = !item.starred;
      save();
      renderList();
    });
  });
  $('matList').querySelectorAll('[data-del]').forEach((btn) => {
    btn.addEventListener('click', () => {
      if (!confirm('删除这条素材？')) return;
      state.items = state.items.filter((x) => x.id !== btn.dataset.del);
      save();
      renderList();
    });
  });
  $('matList').querySelectorAll('[data-copy]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const item = state.items.find((x) => x.id === btn.dataset.copy);
      try {
        await navigator.clipboard.writeText(item.content);
        toast('已复制');
      } catch (_) {
        prompt('手动复制：', item.content);
      }
    });
  });
  $('matList').querySelectorAll('[data-edit]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const item = state.items.find((x) => x.id === btn.dataset.edit);
      editId = item.id;
      fillForm(item);
      document.querySelector('[data-tab="add"]').click();
      fillForm(item);
    });
  });
}

function fillForm(item) {
  $('fType').value = item.type;
  $('fTheme').value = item.theme;
  $('fContent').value = item.content;
  $('fSource').value = item.source || '';
  $('fTags').value = (item.tags || []).join(',');
  $('formTitle').textContent = '编辑素材';
  $('saveBtn').textContent = '更新';
  $('cancelBtn').classList.remove('hidden');
}

function resetForm() {
  if (editId) return;
  $('fType').value = '金句';
  $('fTheme').value = '经济发展';
  $('fContent').value = '';
  $('fSource').value = '';
  $('fTags').value = '';
  $('formTitle').textContent = '录入素材';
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
  const content = $('fContent').value.trim();
  if (!content) return toast('请填写内容');
  const data = {
    type: $('fType').value,
    theme: $('fTheme').value,
    content,
    source: $('fSource').value.trim(),
    tags: $('fTags').value.split(/[,，、]/).map((s) => s.trim()).filter(Boolean),
  };
  if (editId) {
    Object.assign(state.items.find((x) => x.id === editId), data);
    editId = null;
    toast('已更新');
  } else {
    state.items.push({ id: 's' + Date.now(), ...data, starred: false, createdAt: Date.now() });
    toast('已保存');
  }
  save();
  resetForm();
  document.querySelector('[data-tab="list"]').click();
});

function renderRandomSelects() {
  const keepT = $('rTheme').value;
  const themes = [...new Set(state.items.map((i) => i.theme).filter(Boolean))];
  $('rTheme').innerHTML = '<option value="">全部主题</option>' + themes.map((t) => `<option>${escapeHtml(t)}</option>`).join('');
  $('rTheme').value = keepT;
}

$('drawBtn').addEventListener('click', () => {
  let pool = state.items.slice();
  const theme = $('rTheme').value;
  const type = $('rType').value;
  if (theme) pool = pool.filter((i) => i.theme === theme);
  if (type) pool = pool.filter((i) => i.type === type);
  if (!pool.length) {
    toast('没有符合条件的素材');
    return;
  }
  const item = pool[Math.floor(Math.random() * pool.length)];
  $('randBox').classList.remove('hidden');
  $('randBox').innerHTML = `
    <div class="row spread mb-12">
      <div class="row tight">
        <span class="badge ${typeCls(item.type)}">${item.type}</span>
        <span class="tag">${escapeHtml(item.theme || '')}</span>
      </div>
      <button class="btn sm" id="randCopy">复制</button>
    </div>
    <div class="quote" style="background:#fff;padding:12px;border-radius:8px">${escapeHtml(item.content)}</div>
    ${item.source ? `<div class="muted mt-12">${escapeHtml(item.source)}</div>` : ''}
    <p class="muted mt-12">练习：用 30 秒口述这条素材可以放在哪篇材料的哪一段。</p>`;
  $('randCopy').addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(item.content);
      toast('已复制');
    } catch (_) {
      prompt('手动复制：', item.content);
    }
  });
});

function escapeHtml(s) {
  return String(s ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

renderList();
