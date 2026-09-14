/* 04 精力番茄钟 */
const KEY = 'exam_pomodoro';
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
  const def = {
    tasks: [],
    nextId: 1,
    days: {}, // 'YYYY-MM-DD': { minutes, pomos, bySubject: {} }
    todayMinutes: 0,
    examDate: '',
    focusMin: 25,
    breakMin: 5,
    lastDate: dayKey(),
  };
  try {
    const s = JSON.parse(localStorage.getItem(KEY) || 'null');
    if (!s) return def;
    const merged = { ...def, ...s };
    if (merged.lastDate !== dayKey()) {
      merged.todayMinutes = 0;
      merged.lastDate = dayKey();
    }
    return merged;
  } catch (_) {
    return def;
  }
}

let state = load();
function save() {
  state.todayMinutes = state.todayMinutes || 0;
  localStorage.setItem(KEY, JSON.stringify(state));
}

// timer runtime (not persisted mid-second)
let runtime = {
  mode: 'focus', // focus | break
  remaining: state.focusMin * 60,
  total: state.focusMin * 60,
  running: false,
  id: null,
};

function pressureScore() {
  const open = state.tasks.filter((t) => !t.done);
  let p = 0;
  open.forEach((t) => {
    p += (t.energy || 3) * (t.estPomos || 1) * 2;
  });
  const minutes = state.todayMinutes || 0;
  p = Math.max(0, p - Math.floor(minutes / 25) * 3);
  return Math.min(100, p);
}

function pressureMeta(p) {
  if (p < 20) return { label: '轻松', color: '#15803d', hint: '节奏不错，保持即可。' };
  if (p < 45) return { label: '正常', color: '#0f766e', hint: '有些待办，按优先级推进。' };
  if (p < 70) return { label: '偏高', color: '#d97706', hint: '建议先拆一个高精力任务，专注 1 个番茄。' };
  return { label: '过载', color: '#dc2626', hint: '压力偏高：先休息 5 分钟，或把任务拆小。' };
}

/* tabs */
$('tabs').addEventListener('click', (e) => {
  const btn = e.target.closest('button[data-tab]');
  if (!btn) return;
  document.querySelectorAll('#tabs button').forEach((b) => b.classList.remove('active'));
  btn.classList.add('active');
  const t = btn.dataset.tab;
  ['focus', 'tasks', 'stats'].forEach((x) => $('tab-' + x).classList.toggle('hidden', x !== t));
  if (t === 'tasks') renderTasks();
  if (t === 'stats') renderStats();
  if (t === 'focus') renderFocus();
});

/* energy slider */
$('taskEnergy').addEventListener('input', () => {
  $('energyVal').textContent = $('taskEnergy').value;
});

$('focusMin').addEventListener('change', () => {
  const v = clamp(+$('focusMin').value || 25, 5, 90);
  $('focusMin').value = v;
  state.focusMin = v;
  if (!runtime.running && runtime.mode === 'focus') {
    runtime.total = v * 60;
    runtime.remaining = v * 60;
    updateTimerUI();
  }
  save();
});

$('breakMin').addEventListener('change', () => {
  const v = clamp(+$('breakMin').value || 5, 1, 30);
  $('breakMin').value = v;
  state.breakMin = v;
  if (!runtime.running && runtime.mode === 'break') {
    runtime.total = v * 60;
    runtime.remaining = v * 60;
    updateTimerUI();
  }
  save();
});

function clamp(n, a, b) { return Math.max(a, Math.min(b, n)); }

$('addTask').addEventListener('click', () => {
  const name = $('taskName').value.trim();
  if (!name) return toast('请填写任务名');
  state.tasks.push({
    id: state.nextId++,
    name,
    subject: $('taskSubject').value,
    energy: +$('taskEnergy').value,
    estPomos: +$('taskPomos').value || 1,
    donePomos: 0,
    done: false,
    createdAt: Date.now(),
  });
  $('taskName').value = '';
  save();
  renderTasks();
  renderFocus();
  toast('任务已添加');
});

function renderTasks() {
  if (!state.tasks.length) {
    $('taskList').innerHTML = '<div class="empty">还没有任务，先添加一个</div>';
    return;
  }
  $('taskList').innerHTML = state.tasks.map((t) => `
    <div class="list-item ${t.done ? '' : ''}" style="${t.done ? 'opacity:.55' : ''}">
      <div class="row spread mb-8">
        <div class="row tight">
          <span class="badge info">${escapeHtml(t.subject)}</span>
          <span class="badge warn">精力 ${t.energy}</span>
          <span class="muted mono">${t.donePomos}/${t.estPomos} 番茄</span>
        </div>
        <div class="row tight">
          <button class="btn sm" data-toggle="${t.id}">${t.done ? '恢复' : '完成'}</button>
          <button class="btn sm danger" data-del="${t.id}">删除</button>
        </div>
      </div>
      <div style="font-weight:650">${escapeHtml(t.name)}</div>
    </div>`).join('');

  $('taskList').querySelectorAll('[data-toggle]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const t = state.tasks.find((x) => x.id === +btn.dataset.toggle);
      t.done = !t.done;
      save();
      renderTasks();
      renderFocus();
    });
  });
  $('taskList').querySelectorAll('[data-del]').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.tasks = state.tasks.filter((x) => x.id !== +btn.dataset.del);
      save();
      renderTasks();
      renderFocus();
    });
  });
}

function renderTaskSelect() {
  const sel = $('currentTask');
  const open = state.tasks.filter((t) => !t.done);
  const keep = sel.value;
  sel.innerHTML = '<option value="">（不关联）</option>' +
    open.map((t) => `<option value="${t.id}">${escapeHtml(t.name)} · 精力${t.energy}</option>`).join('');
  if (open.some((t) => String(t.id) === keep)) sel.value = keep;
}

function daysLeft() {
  if (!state.examDate) return null;
  const a = new Date(dayKey() + 'T00:00:00');
  const b = new Date(state.examDate + 'T00:00:00');
  return Math.ceil((b - a) / 86400000);
}

function renderFocus() {
  renderTaskSelect();
  $('todayMin').textContent = (state.todayMinutes || 0) + ' 分';
  const day = state.days[dayKey()] || { pomos: 0 };
  $('todayPomo').textContent = day.pomos || 0;

  const left = daysLeft();
  $('cd').textContent = left === null ? '未设置' : left > 0 ? left + ' 天' : left === 0 ? '今天' : '已结束';

  const p = pressureScore();
  $('pressureVal').textContent = p;
  const meta = pressureMeta(p);
  $('pressureBar').style.width = p + '%';
  $('pressureBar').style.background = meta.color;
  $('pressureLabel').textContent = meta.label;
  $('pressureHint').textContent = meta.hint;
}

function updateTimerUI() {
  const m = Math.floor(runtime.remaining / 60);
  const s = runtime.remaining % 60;
  $('timeText').textContent = `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
  const pct = runtime.total ? ((runtime.total - runtime.remaining) / runtime.total) * 100 : 0;
  $('ring').style.setProperty('--p', pct + '%');
  $('phaseText').textContent = runtime.mode === 'focus'
    ? (runtime.running ? '专注中' : '待开始专注')
    : (runtime.running ? '休息中' : '待休息');
  $('startPause').textContent = runtime.running ? '暂停' : (runtime.remaining < runtime.total ? '继续' : '开始');
}

function tick() {
  if (runtime.remaining <= 0) {
    completePhase();
    return;
  }
  runtime.remaining -= 1;
  updateTimerUI();
}

function startTimer() {
  if (runtime.running) return;
  runtime.running = true;
  runtime.id = setInterval(tick, 1000);
  updateTimerUI();
}

function pauseTimer() {
  runtime.running = false;
  clearInterval(runtime.id);
  updateTimerUI();
}

function resetTimer() {
  pauseTimer();
  runtime.total = (runtime.mode === 'focus' ? state.focusMin : state.breakMin) * 60;
  runtime.remaining = runtime.total;
  updateTimerUI();
}

function switchMode(mode) {
  pauseTimer();
  runtime.mode = mode;
  runtime.total = (mode === 'focus' ? state.focusMin : state.breakMin) * 60;
  runtime.remaining = runtime.total;
  updateTimerUI();
}

function completePhase() {
  pauseTimer();
  if (runtime.mode === 'focus') {
    const mins = state.focusMin;
    state.todayMinutes = (state.todayMinutes || 0) + mins;
    const dk = dayKey();
    state.days[dk] = state.days[dk] || { minutes: 0, pomos: 0, bySubject: {} };
    state.days[dk].minutes += mins;
    state.days[dk].pomos += 1;

    const taskId = +$('currentTask').value;
    const task = state.tasks.find((t) => t.id === taskId);
    const subject = task ? task.subject : '未分类';
    state.days[dk].bySubject[subject] = (state.days[dk].bySubject[subject] || 0) + mins;
    if (task) {
      task.donePomos += 1;
      if (task.donePomos >= task.estPomos) task.done = true;
    }
    save();
    renderFocus();
    toast('完成一个专注番茄！去休息吧');
    switchMode('break');
  } else {
    toast('休息结束，准备下一轮');
    switchMode('focus');
  }
}

$('startPause').addEventListener('click', () => {
  if (runtime.running) pauseTimer();
  else startTimer();
});
$('resetBtn').addEventListener('click', resetTimer);
$('skipBtn').addEventListener('click', completePhase);

function renderStats() {
  const now = new Date();
  const year = now.getFullYear();
  const month = now.getMonth();
  const first = new Date(year, month, 1);
  const startPad = first.getDay(); // 0 Sun
  const daysInMonth = new Date(year, month + 1, 0).getDate();
  const labels = ['日', '一', '二', '三', '四', '五', '六'];
  let html = labels.map((d) => `<div class="muted" style="text-align:center;font-size:11px">${d}</div>`).join('');
  for (let i = 0; i < startPad; i++) html += '<div></div>';
  for (let d = 1; d <= daysInMonth; d++) {
    const key = `${year}-${String(month + 1).padStart(2, '0')}-${String(d).padStart(2, '0')}`;
    const mins = (state.days[key] && state.days[key].minutes) || 0;
    let lvl = '';
    if (mins >= 120) lvl = 'l4';
    else if (mins >= 80) lvl = 'l3';
    else if (mins >= 40) lvl = 'l2';
    else if (mins > 0) lvl = 'l1';
    html += `<div class="d ${lvl}" title="${key} ${mins}分钟">${d}</div>`;
  }
  $('heatmap').innerHTML = html;

  const bySubject = {};
  Object.values(state.days).forEach((day) => {
    Object.entries(day.bySubject || {}).forEach(([s, m]) => {
      bySubject[s] = (bySubject[s] || 0) + m;
    });
  });
  const total = Object.values(bySubject).reduce((a, b) => a + b, 0);
  $('subjectStats').innerHTML = total
    ? Object.entries(bySubject).sort((a, b) => b[1] - a[1]).map(([s, m]) => `
        <div class="bar-row" style="display:grid;grid-template-columns:72px 1fr 56px;gap:8px;align-items:center;margin-bottom:8px;font-size:12px">
          <span>${escapeHtml(s)}</span>
          <div style="height:10px;background:var(--bg-deep);border-radius:999px;overflow:hidden">
            <span style="display:block;height:100%;width:${Math.round(m/total*100)}%;background:linear-gradient(90deg,var(--accent),var(--accent-2))"></span>
          </div>
          <span class="mono">${m}分</span>
        </div>`).join('')
    : '<div class="empty">本月暂无专注记录</div>';
}

function escapeHtml(s) {
  return String(s ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

$('focusMin').value = state.focusMin;
$('breakMin').value = state.breakMin;
runtime.total = state.focusMin * 60;
runtime.remaining = runtime.total;
renderFocus();
updateTimerUI();
renderTasks();
