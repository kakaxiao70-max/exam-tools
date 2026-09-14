/* 07 闪卡挖空背诵 */
const KEY = 'exam_cloze';
const $ = (id) => document.getElementById(id);
const toast = (msg) => {
  const el = $('toast');
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.remove('show'), 1800);
};

function sampleCards() {
  return [
    {
      id: 'c1',
      title: '新发展理念',
      body: '【创新】、协调、绿色、开放、共享是新发展理念。创新是引领发展的第一动力，协调是持续健康发展的内在要求，绿色是永续发展的必要条件，开放是国家繁荣发展的必由之路，共享是中国特色社会主义的本质要求。',
      tags: ['政治', '中特'],
      mastery: 1,
      createdAt: Date.now(),
    },
    {
      id: 'c2',
      title: '实践与认识',
      body: '实践是认识的基础：实践是认识的【来源】、是认识发展的【动力】、是检验认识真理性的唯一【标准】、是认识的【目的】。',
      tags: ['马原'],
      mastery: 0,
      createdAt: Date.now(),
    },
    {
      id: 'c3',
      title: '主要矛盾',
      body: '我国社会主要矛盾已经转化为人民日益增长的美好生活需要和不平衡不充分的发展之间的矛盾。',
      tags: ['政治'],
      mastery: 2,
      createdAt: Date.now(),
    },
  ];
}

function load() {
  try {
    const s = JSON.parse(localStorage.getItem(KEY) || 'null');
    if (s && Array.isArray(s.cards)) return s;
  } catch (_) {}
  return { cards: sampleCards(), nextId: 4 };
}

let state = load();
function save() { localStorage.setItem(KEY, JSON.stringify(state)); }

let reciteIdx = 0;
let reciteTag = '';
let revealed = new Set();
let editId = null;

/* tabs */
$('tabs').addEventListener('click', (e) => {
  const btn = e.target.closest('button[data-tab]');
  if (!btn) return;
  document.querySelectorAll('#tabs button').forEach((b) => b.classList.remove('active'));
  btn.classList.add('active');
  const t = btn.dataset.tab;
  ['recite', 'manage', 'add'].forEach((x) => $('tab-' + x).classList.toggle('hidden', x !== t));
  if (t === 'recite') renderRecite();
  if (t === 'manage') renderManage();
  if (t === 'add') resetForm();
});

function allTags() {
  const set = new Set();
  state.cards.forEach((c) => (c.tags || []).forEach((t) => set.add(t)));
  return [...set];
}

function filteredCards() {
  if (!reciteTag) return state.cards;
  return state.cards.filter((c) => (c.tags || []).includes(reciteTag));
}

function parseBlanks(body) {
  // return { html, blanks:[text] }
  const blanks = [];
  const html = escapeHtml(body).replace(/【([^】]+)】/g, (_, w) => {
    const i = blanks.length;
    blanks.push(w);
    return `<span class="blank" data-i="${i}" title="点击查看">${escapeHtml(w)}</span>`;
  });
  return { html, blanks };
}

function autoCloze(body, mode) {
  if (mode === 'none') return body;
  // first expand explicit
  let text = body;
  if (mode === 'long') {
    // find CJK words >= 4 chars not already blanked
    text = text.replace(/(?<!【)([一-龥]{4,8})(?!】)/g, (m) => {
      // skip if inside already processed - simple approach: only first 3 matches
      return m;
    });
    // better: sequential first N long words
    let count = 0;
    text = text.replace(/[一-龥]{4,8}/g, (m) => {
      if (count >= 4) return m;
      // avoid double
      count += 1;
      return `【${m}】`;
    });
  } else if (mode === 'first') {
    // blank first 2-3 key-like segments per sentence
    const parts = text.split(/(?<=[。；;])/);
    text = parts.map((p) => {
      const m = p.match(/[一-龥]{2,10}/g);
      if (!m) return p;
      const target = m.sort((a, b) => b.length - a.length)[0];
      return p.replace(target, `【${target}】`);
    }).join('');
  }
  return text;
}

function renderRecite() {
  const tags = allTags();
  const keep = reciteTag;
  $('tagFilter').innerHTML = '<option value="">全部标签</option>' + tags.map((t) => `<option>${escapeHtml(t)}</option>`).join('');
  $('tagFilter').value = keep;

  const cards = filteredCards();
  if (!cards.length) {
    $('clozeBox').innerHTML = '<div class="empty">没有卡片，去「录入」添加</div>';
    $('progressText').textContent = '0 / 0';
    return;
  }
  if (reciteIdx >= cards.length) reciteIdx = 0;
  const card = cards[reciteIdx];
  $('progressText').textContent = `${reciteIdx + 1} / ${cards.length}`;
  const { html } = parseBlanks(card.body);
  $('clozeBox').innerHTML = `
    <div class="muted" style="font-size:12px;margin-bottom:8px">${escapeHtml(card.title)} ${(card.tags || []).map((t) => `<span class="tag">${escapeHtml(t)}</span>`).join(' ')}</div>
    <div>${html}</div>`;
  $('clozeBox').querySelectorAll('.blank').forEach((el) => {
    if (revealed.has(card.id + ':' + el.dataset.i)) el.classList.add('show');
    el.addEventListener('click', () => {
      el.classList.toggle('show');
      revealed.add(card.id + ':' + el.dataset.i);
    });
  });
  document.querySelectorAll('#masteryBtns [data-m]').forEach((btn) => {
    btn.classList.toggle('active', +btn.dataset.m === (card.mastery ?? 0));
  });
}

$('tagFilter').addEventListener('change', () => {
  reciteTag = $('tagFilter').value;
  reciteIdx = 0;
  renderRecite();
});

$('nextCard').addEventListener('click', () => {
  const n = filteredCards().length;
  if (!n) return;
  reciteIdx = (reciteIdx + 1) % n;
  renderRecite();
});
$('prevCard').addEventListener('click', () => {
  const n = filteredCards().length;
  if (!n) return;
  reciteIdx = (reciteIdx - 1 + n) % n;
  renderRecite();
});

$('revealAll').addEventListener('click', () => {
  $('clozeBox').querySelectorAll('.blank').forEach((el) => {
    el.classList.add('show');
    revealed.add(filteredCards()[reciteIdx]?.id + ':' + el.dataset.i);
  });
});
$('hideAll').addEventListener('click', () => {
  $('clozeBox').querySelectorAll('.blank').forEach((el) => el.classList.remove('show'));
});

$('masteryBtns').addEventListener('click', (e) => {
  const btn = e.target.closest('[data-m]');
  if (!btn) return;
  const cards = filteredCards();
  const card = cards[reciteIdx];
  if (!card) return;
  card.mastery = +btn.dataset.m;
  save();
  renderRecite();
  toast('掌握度已更新');
});

/* manage */
function renderManage() {
  const q = $('search').value.trim().toLowerCase();
  let cards = state.cards;
  if (q) {
    cards = cards.filter((c) =>
      (c.title + c.body + (c.tags || []).join('')).toLowerCase().includes(q)
    );
  }
  $('cardCount').textContent = state.cards.length;
  if (!cards.length) {
    $('cardList').innerHTML = '<div class="empty">暂无卡片</div>';
    return;
  }
  const mlabel = ['生疏', '在背', '熟悉', '掌握'];
  $('cardList').innerHTML = cards.map((c) => `
    <div class="list-item">
      <div class="row spread mb-8">
        <strong>${escapeHtml(c.title)}</strong>
        <span class="badge info">${mlabel[c.mastery ?? 0]}</span>
      </div>
      <div class="card-preview">${escapeHtml(c.body).slice(0, 120)}${c.body.length > 120 ? '…' : ''}</div>
      <div class="row mt-8">${(c.tags || []).map((t) => `<span class="tag">${escapeHtml(t)}</span>`).join('')}</div>
      <div class="row mt-12">
        <button class="btn sm" data-edit="${c.id}">编辑</button>
        <button class="btn sm danger" data-del="${c.id}">删除</button>
      </div>
    </div>`).join('');

  $('cardList').querySelectorAll('[data-del]').forEach((btn) => {
    btn.addEventListener('click', () => {
      if (!confirm('删除这张卡片？')) return;
      state.cards = state.cards.filter((c) => c.id !== btn.dataset.del);
      save();
      renderManage();
    });
  });
  $('cardList').querySelectorAll('[data-edit]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const c = state.cards.find((x) => x.id === btn.dataset.edit);
      editId = c.id;
      $('fTitle').value = c.title;
      $('fBody').value = c.body;
      $('fTags').value = (c.tags || []).join(',');
      $('addTitle').textContent = '编辑卡片';
      $('saveCard').textContent = '更新卡片';
      $('cancelEdit').classList.remove('hidden');
      document.querySelector('[data-tab="add"]').click();
      // keep values after resetForm - fix: don't full reset
      $('fTitle').value = c.title;
      $('fBody').value = c.body;
      $('fTags').value = (c.tags || []).join(',');
      $('addTitle').textContent = '编辑卡片';
      $('saveCard').textContent = '更新卡片';
      $('cancelEdit').classList.remove('hidden');
    });
  });
}

$('search').addEventListener('input', renderManage);

function resetForm() {
  if (editId) return;
  $('fTitle').value = '';
  $('fBody').value = '';
  $('fTags').value = '';
  $('autoMode').value = 'none';
  $('addTitle').textContent = '录入知识点';
  $('saveCard').textContent = '保存卡片';
  $('cancelEdit').classList.add('hidden');
  $('previewBox').classList.add('hidden');
}

$('cancelEdit').addEventListener('click', () => {
  editId = null;
  resetForm();
  document.querySelector('[data-tab="manage"]').click();
});

$('previewCard').addEventListener('click', () => {
  const body = autoCloze($('fBody').value, $('autoMode').value);
  const { html, blanks } = parseBlanks(body);
  $('previewBox').classList.remove('hidden');
  $('previewBox').innerHTML = `
    <h3>挖空预览（${blanks.length} 空）</h3>
    <div class="cloze-card" style="min-height:80px">${html}</div>
    <p class="muted mt-8">关键词：${blanks.map((b) => escapeHtml(b)).join('、') || '无'}</p>`;
  $('previewBox').querySelectorAll('.blank').forEach((el) => el.classList.add('show'));
});

$('saveCard').addEventListener('click', () => {
  const title = $('fTitle').value.trim();
  let body = $('fBody').value.trim();
  if (!title || !body) return toast('请填写标题和正文');
  body = autoCloze(body, $('autoMode').value);
  const tags = $('fTags').value.split(/[,，、]/).map((s) => s.trim()).filter(Boolean);
  if (editId) {
    const c = state.cards.find((x) => x.id === editId);
    Object.assign(c, { title, body, tags });
    editId = null;
    toast('已更新');
  } else {
    state.cards.push({
      id: 'c' + Date.now(),
      title, body, tags,
      mastery: 0,
      createdAt: Date.now(),
    });
    toast('已保存');
  }
  save();
  resetForm();
  document.querySelector('[data-tab="manage"]').click();
});

function escapeHtml(s) {
  return String(s ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

renderRecite();
