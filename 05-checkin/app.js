/* 05 学习打卡 */
const KEY = 'exam_checkin';
const SUBJECTS = ['数学', '英语', '政治', '专业课', '其他'];

const $ = (id) => document.getElementById(id);
const toast = (msg) => {
  const el = $('toast');
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.remove('show'), 1800);
};

function dayKey(d = new Date()) {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

function load() {
  try {
    const s = JSON.parse(localStorage.getItem(KEY) || 'null');
    if (s && s.entries) return s;
  } catch (_) {}
  const entries = {};
  // seed demo for last 5 days lightly so charts aren't empty on first open
  const demo = [40, 65, 0, 90, 55, 30, 70];
  for (let i = 6; i >= 0; i--) {
    if (i === 0) continue;
    const d = new Date();
    d.setDate(d.getDate() - i);
    const mins = demo[6 - i];
    if (!mins) continue;
    entries[dayKey(d)] = {
      subjects: {
        数学: Math.round(mins * 0.4),
        英语: Math.round(mins * 0.3),
        政治: mins - Math.round(mins * 0.4) - Math.round(mins * 0.3),
      },
      completion: 60 + (i * 5) % 30,
      mood: '😐',
      reflection: '',
      updatedAt: d.getTime(),
    };
  }
  return { entries };
}

let state = load();
function save() { localStorage.setItem(KEY, JSON.stringify(state)); }

let mood = '';

/* tabs */
$('tabs').addEventListener('click', (e) => {
  const btn = e.target.closest('button[data-tab]');
  if (!btn) return;
  document.querySelectorAll('#tabs button').forEach((b) => b.classList.remove('active'));
  btn.classList.add('active');
  const t = btn.dataset.tab;
  ['today', 'week', 'month', 'history'].forEach((x) => $('tab-' + x).classList.toggle('hidden', x !== t));
  if (t === 'today') renderToday();
  if (t === 'week') renderWeek();
  if (t === 'month') renderMonth();
  if (t === 'history') renderHistory();
});

function totalOf(entry) {
  if (!entry) return 0;
  return Object.values(entry.subjects || {}).reduce((a, b) => a + (+b || 0), 0);
}

function streak() {
  let n = 0;
  const d = new Date();
  for (;;) {
    const key = dayKey(d);
    if (state.entries[key] && totalOf(state.entries[key]) > 0) {
      n += 1;
      d.setDate(d.getDate() - 1);
    } else {
      // allow today not checked yet
      if (n === 0 && key === dayKey()) {
        d.setDate(d.getDate() - 1);
        continue;
      }
      break;
    }
  }
  return n;
}

function last7() {
  const out = [];
  for (let i = 6; i >= 0; i--) {
    const d = new Date();
    d.setDate(d.getDate() - i);
    const key = dayKey(d);
    out.push({ key, date: d, minutes: totalOf(state.entries[key]) });
  }
  return out;
}

function renderSubjectInputs() {
  const today = state.entries[dayKey()];
  $('subjectInputs').innerHTML = SUBJECTS.map((s) => `
    <div class="field" style="grid-template-columns:56px 1fr;display:grid;align-items:center;gap:10px;margin-bottom:8px">
      <label style="margin:0">${s}</label>
      <input type="number" min="0" max="999" data-subj="${s}" value="${today?.subjects?.[s] ?? 0}" />
    </div>`).join('');
}

function renderToday() {
  const key = dayKey();
  const d = new Date();
  $('todayTitle').textContent = `今日学习记录 · ${d.getMonth() + 1}月${d.getDate()}日`;
  $('streakBadge').textContent = `连续 ${streak()} 天`;
  renderSubjectInputs();
  const today = state.entries[key];
  $('completion').value = today?.completion ?? 70;
  $('completionVal').textContent = $('completion').value + '%';
  $('reflection').value = today?.reflection || '';
  mood = today?.mood || '';
  document.querySelectorAll('#moodRow .chip').forEach((c) => {
    c.classList.toggle('active', c.dataset.mood === mood);
  });
  $('saveHint').textContent = today ? '今日已保存，可修改后再次保存' : '尚未打卡';

  const week = last7();
  const weekMin = week.reduce((a, b) => a + b.minutes, 0);
  const weekDays = week.filter((x) => x.minutes > 0).length;
  const comps = week.map((x) => state.entries[x.key]?.completion).filter((v) => v != null);
  $('weekMin').textContent = weekMin + ' 分';
  $('weekComp').textContent = comps.length ? Math.round(comps.reduce((a, b) => a + b, 0) / comps.length) + '%' : '—';
  $('weekDays').textContent = weekDays;
  $('todayMin').textContent = (today ? totalOf(today) : 0) + ' 分';
}

$('completion').addEventListener('input', () => {
  $('completionVal').textContent = $('completion').value + '%';
});

$('moodRow').addEventListener('click', (e) => {
  const btn = e.target.closest('[data-mood]');
  if (!btn) return;
  mood = btn.dataset.mood;
  document.querySelectorAll('#moodRow .chip').forEach((c) => c.classList.toggle('active', c === btn));
});

$('saveToday').addEventListener('click', () => {
  const subjects = {};
  document.querySelectorAll('[data-subj]').forEach((inp) => {
    const v = Math.max(0, +inp.value || 0);
    if (v > 0) subjects[inp.dataset.subj] = v;
  });
  state.entries[dayKey()] = {
    subjects,
    completion: +$('completion').value,
    mood: mood || '😐',
    reflection: $('reflection').value.trim(),
    updatedAt: Date.now(),
  };
  save();
  renderToday();
  toast('打卡成功');
});

function chart(el, data, { labelFmt } = {}) {
  const max = Math.max(1, ...data.map((d) => d.minutes));
  el.innerHTML = data.map((d) => {
    const h = Math.round((d.minutes / max) * 100);
    return `<div class="col">
      <div class="bar" style="height:${d.minutes ? Math.max(h, 6) : 2}px;${d.minutes ? '' : 'background:#e7e2d8'}"></div>
      <div class="lbl">${labelFmt ? labelFmt(d) : d.label}</div>
    </div>`;
  }).join('');
}

function renderWeek() {
  const week = last7().map((x) => ({
    ...x,
    label: `${x.date.getMonth() + 1}/${x.date.getDate()}`,
  }));
  chart($('weekChart'), week);

  const by = {};
  week.forEach((x) => {
    const e = state.entries[x.key];
    if (!e) return;
    Object.entries(e.subjects || {}).forEach(([s, m]) => {
      by[s] = (by[s] || 0) + (+m || 0);
    });
  });
  const total = Object.values(by).reduce((a, b) => a + b, 0);
  $('weekSubjects').innerHTML = total
    ? Object.entries(by).sort((a, b) => b[1] - a[1]).map(([s, m]) => `
        <div class="subject-row">
          <span>${s}</span>
          <div style="height:10px;background:var(--bg-deep);border-radius:999px;overflow:hidden">
            <span style="display:block;height:100%;width:${Math.round(m/total*100)}%;background:linear-gradient(90deg,var(--accent),var(--accent-2))"></span>
          </div>
          <span class="mono">${m}分</span>
        </div>`).join('')
    : '<div class="empty">本周暂无数据</div>';
}

function renderMonth() {
  const now = new Date();
  const year = now.getFullYear();
  const month = now.getMonth();
  const daysInMonth = new Date(year, month + 1, 0).getDate();
  const data = [];
  let total = 0;
  let max = 0;
  let days = 0;
  for (let d = 1; d <= daysInMonth; d++) {
    const key = `${year}-${String(month + 1).padStart(2, '0')}-${String(d).padStart(2, '0')}`;
    const minutes = totalOf(state.entries[key]);
    total += minutes;
    if (minutes > max) max = minutes;
    if (minutes > 0) days += 1;
    data.push({ minutes, label: d % 5 === 0 || d === 1 ? String(d) : '' });
  }
  chart($('monthChart'), data);
  $('mTotal').textContent = total + ' 分';
  $('mAvg').textContent = (days ? Math.round(total / days) : 0) + ' 分';
  $('mMax').textContent = max + ' 分';
  $('mDays').textContent = days;
}

function renderHistory() {
  const keys = Object.keys(state.entries).sort().reverse();
  if (!keys.length) {
    $('historyList').innerHTML = '<div class="empty">暂无历史</div>';
    return;
  }
  $('historyList').innerHTML = keys.map((k) => {
    const e = state.entries[k];
    const subj = Object.entries(e.subjects || {}).map(([s, m]) => `${s} ${m}分`).join(' · ') || '无科目记录';
    return `<div class="list-item">
      <div class="row spread mb-8">
        <strong class="mono">${k}</strong>
        <span class="row tight">
          <span class="badge teal">完成度 ${e.completion ?? 0}%</span>
          <span class="tag">${e.mood || '—'}</span>
          <span class="muted">${totalOf(e)} 分</span>
        </span>
      </div>
      <div class="muted">${escapeHtml(subj)}</div>
      ${e.reflection ? `<div class="mt-8" style="font-size:13px">${escapeHtml(e.reflection)}</div>` : ''}
    </div>`;
  }).join('');
}

$('exportBtn').addEventListener('click', () => {
  const blob = new Blob([JSON.stringify(state, null, 2)], { type: 'application/json' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `学习打卡-${dayKey()}.json`;
  a.click();
  URL.revokeObjectURL(a.href);
});

function escapeHtml(s) {
  return String(s ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

renderToday();
