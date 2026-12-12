/* Attendance RFID dashboard (plain JavaScript, no build step) */
const $ = (id) => document.getElementById(id);
const TZ = 'Asia/Jakarta';

const isoDate = (d) => d.toLocaleDateString('en-CA', { timeZone: TZ });          // 2026-12-31
const isoToday = () => isoDate(new Date());
const fmtDate = (v, opts = { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric' }) =>
  v ? new Date(String(v).slice(0, 10) + 'T00:00:00').toLocaleDateString('en-GB', opts) : '-';
const fmtClock = (v) => new Date(v).toLocaleTimeString('en-GB', { timeZone: TZ });
const fmtDateTime = (v) => `${fmtDate(isoDate(new Date(v)))}, ${fmtClock(v).slice(0, 5)}`;
const hm = (t) => String(t || '').slice(0, 5);                                   // 07:30:00 -> 07:30
const esc = (s = '') => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const icon = (name) => `<svg><use href="/static/icons.svg#${name}"/></svg>`;
const plural = (n, word) => `${n} ${word}${Number(n) === 1 ? '' : 's'}`;

const LABELS = {
  on_time: 'On time', late: 'Late', absent: 'Absent', sick: 'Sick', excused: 'Excused',
  ok: 'Present', duplicate: 'Already recorded', unknown: 'Unknown card', disabled: 'Card disabled', enrolled: 'Card registered',
};
const badge = (s) => `<span class="status ${esc(s)}">${esc(LABELS[s] || s)}</span>`;
const emptyRow = (cols, text) => `<tr><td colspan="${cols}" class="empty-state">${text}</td></tr>`;
const rowButtons = (id, what) => `<button class="icon-button" title="Edit" aria-label="Edit ${esc(what)}" data-edit="${id}">${icon('pencil-simple')}</button><button class="icon-button delete" title="Delete" aria-label="Delete ${esc(what)}" data-del="${id}">${icon('trash')}</button>`;

async function api(url, opts) {
  const r = await fetch(url, opts);
  if (!r.ok) {
    let msg = r.statusText || 'The server did not answer';
    try {
      const { detail } = await r.json();
      msg = typeof detail === 'string' ? detail : detail.map(d => `${d.loc.at(-1)}: ${d.msg}`).join(', ');
    } catch (_) { /* not JSON, keep the status text */ }
    throw Object.assign(new Error(msg), { status: r.status });
  }
  return r.json();
}

/* ---------- message at the bottom, with Undo after an edit ---------- */
let toastTimer;
function toast(msg, changeId) {
  const el = $('toast');
  $('toast-text').textContent = msg;
  $('toast-undo').hidden = !changeId;
  $('toast-undo').onclick = () => undo(changeId);
  if (el.matches(':popover-open')) el.hidePopover();
  el.showPopover();
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.matches(':popover-open') && el.hidePopover(), changeId ? 8000 : 3500);
}
async function undo(changeId) {
  try {
    const r = await admin(`/api/changes/${changeId}/undo`);
    toast('Undone: ' + r.summary);
    refresh(); checkHealth();
  } catch (e) { showError(e); }
}
const showError = (e) => { if (e.message !== 'Cancelled') toast(e.message); };

/* ---------- admin key ---------- */
let adminKey = sessionStorage.getItem('adminKey') || '';
const checkKey = (key) => api('/api/admin/check', { headers: { 'X-Admin-Key': key } });

function askKey() {
  return new Promise((resolve, reject) => {
    const dialog = $('key-dialog');
    let done = false;
    $('key-form').reset();
    $('key-error').textContent = '';
    $('key-cancel').onclick = () => dialog.close();
    dialog.onclose = () => { if (!done) reject(new Error('Cancelled')); };
    $('key-form').onsubmit = async (e) => {
      e.preventDefault();
      const key = $('key-input').value.trim();
      try {
        await checkKey(key);
        adminKey = key;
        sessionStorage.setItem('adminKey', key);
        done = true;
        dialog.close();
        resolve();
      } catch (err) {
        $('key-error').textContent = err.status === 401 ? 'That key is not correct. Try again.' : err.message;
        $('key-input').select();
      }
    };
    dialog.showModal();
  });
}
async function admin(url, method = 'POST', body) {
  if (!adminKey) await askKey();
  try {
    return await api(url, {
      method,
      headers: { 'Content-Type': 'application/json', 'X-Admin-Key': adminKey },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch (e) {
    if (e.status !== 401) throw e;
    adminKey = '';                                   // the key was changed on the server
    sessionStorage.removeItem('adminKey');
    return admin(url, method, body);
  }
}

/* ---------- one pop-up for every form and confirmation ---------- */
const modal = $('modal');
const closeModal = () => modal.close();
modal.addEventListener('click', (e) => { if (e.target === modal && !modal.querySelector('input, select')) closeModal(); });

/* onSave does the work; an error is shown inside the pop-up and keeps it open.
   extra: more buttons, as {label, danger, run} */
function openForm({ title, body, save = 'Save', danger = false, onSave, extra = [] }) {
  modal.innerHTML = `<form><h2>${esc(title)}</h2>${body}<p class="form-error" role="alert"></p>
    <div class="dialog-actions">${extra.map((x, i) => `<button type="button" class="button ${x.danger ? 'danger' : 'quiet'}" data-extra="${i}">${esc(x.label)}</button>`).join('')}
    <button type="button" class="button quiet" data-close>${onSave ? 'Cancel' : 'Close'}</button>
    ${onSave ? `<button class="button ${danger ? 'danger' : ''}">${esc(save)}</button>` : ''}</div></form>`;
  const form = modal.querySelector('form');
  const run = async (fn) => {
    const buttons = form.querySelectorAll('button');
    form.querySelector('.form-error').textContent = '';
    buttons.forEach(b => b.disabled = true);          // a double click cannot save twice
    try { await fn(); } catch (e) { if (e.message !== 'Cancelled') form.querySelector('.form-error').textContent = e.message; }
    buttons.forEach(b => b.disabled = false);
  };
  form.onsubmit = (e) => { e.preventDefault(); if (onSave) run(onSave); };
  form.querySelector('[data-close]').onclick = closeModal;
  form.querySelectorAll('[data-extra]').forEach(b => b.onclick = () => run(extra[b.dataset.extra].run));
  if (!modal.open) modal.showModal();
}
/* Sends an edit, closes the pop-up and offers Undo. */
async function saveEdit(message, url, method, body) {
  const r = await admin(url, method, body);
  if (modal.open) closeModal();
  toast(message, r.change_id);
  refresh();
}
const confirmDelete = (title, text, url) => openForm({
  title, save: 'Delete', danger: true, body: `<p class="warning">${text} You can undo this afterwards.</p>`,
  onSave: () => saveEdit('Deleted', url, 'DELETE'),
});
const studentOptions = (students, selectedId) => students.map(s =>
  `<option value="${s.id}" ${s.id === selectedId ? 'selected' : ''}>${esc(s.name)}${s.student_no ? ' (' + esc(s.student_no) + ')' : ''}</option>`).join('');

/* ---------- navigation ---------- */
const VIEWS = {
  overview: ['Overview', '', () => { loadOverview(); loadTrends(); }],
  attendance: ['Attendance', 'Find, add and correct records', loadAttendance],
  classes: ['Classes', 'Plan classes and set when students are late', loadClasses],
  students: ['Students', 'Select a name to see the full history', loadStudents],
  student: ['Student history', '', loadStudent],
  unknown: ['Unknown cards', 'Cards the reader saw that belong to nobody yet', loadUnknown],
  changes: ['Undo and backup', 'Take back an edit, or save a copy of everything', loadChanges],
};
let currentView = 'overview';
const refresh = () => VIEWS[currentView][2]();
function setView(view) {
  currentView = view;
  const [title, sub] = VIEWS[view];
  document.querySelectorAll('.view').forEach(x => x.classList.toggle('active', x.id === `view-${view}`));
  const tab = view === 'student' ? 'students' : view;
  document.querySelectorAll('.nav-item').forEach(x => x.classList.toggle('active', x.dataset.view === tab));
  $('more-btn').classList.toggle('active', ['unknown', 'changes'].includes(view));
  $('page-title').textContent = title;
  $('page-sub').textContent = sub;
  scrollTo(0, 0);
  refresh();
}
document.querySelectorAll('[data-view]').forEach(b => b.addEventListener('click', () => setView(b.dataset.view)));
document.querySelectorAll('[data-goto]').forEach(b => b.addEventListener('click', () => {
  if ($('more-menu').matches(':popover-open')) $('more-menu').hidePopover();
  setView(b.dataset.goto);
}));

/* ---------- light and dark ---------- */
const showThemeIcon = () => $('theme-icon').setAttribute('href', `/static/icons.svg#${document.documentElement.dataset.theme === 'dark' ? 'sun' : 'moon'}`);
$('theme-btn').addEventListener('click', () => {
  const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
  document.documentElement.dataset.theme = next;
  localStorage.setItem('theme', next);
  showThemeIcon();
});

/* ---------- overview ---------- */
let overview = null;
async function loadOverview() {
  const q = new URLSearchParams({ day: $('overview-date').value || isoToday() });
  if ($('overview-class').value) q.set('class_id', $('overview-class').value);
  try { overview = await api('/api/dashboard?' + q); } catch (e) { toast(e.message); return; }
  const { summary: s, classes, recent, not_present } = overview;
  const chosen = $('overview-class').value;
  $('session-field').hidden = !classes.length;
  $('overview-class').innerHTML = '<option value="">Whole day</option>' + classes.map(c => `<option value="${c.id}">${esc(c.name)}, ${hm(c.start_time)}</option>`).join('');
  if (classes.some(c => String(c.id) === chosen)) $('overview-class').value = chosen;
  else if (chosen) { loadOverview(); return; }       // that class is gone, show the whole day

  $('total-students').textContent = s.total_students;
  $('present-count').textContent = s.present;
  $('ontime-caption').textContent = `${s.on_time} on time`;
  $('late-count').textContent = s.late;
  $('absent-count').textContent = s.absent;
  $('absent-caption').textContent = s.away ? `${s.away} more sick or excused` : 'See who is missing';
  $('rate-value').textContent = `${s.attendance_rate}%`;
  $('rate-donut').style.setProperty('--rate', s.attendance_rate);
  $('rate-caption').textContent = `${s.present} of ${s.total_students - s.away} expected students`;

  // Sick or excused belongs to one class, so a class must be chosen if the day has any.
  const pickClass = classes.length && !$('overview-class').value;
  $('absent-hint').textContent = pickClass ? 'Choose a class above to mark someone as sick or excused.'
    : 'Sick and excused do not lower the attendance percentage.';
  if (!$('absent-list').contains(document.activeElement)) {        // do not close a menu that is in use
    $('absent-list').innerHTML = not_present.length ? not_present.map(x => `<li><span><b>${esc(x.name)}</b></span>${pickClass ? badge(x.status || 'absent')
      : `<select data-student="${x.id}" aria-label="Status of ${esc(x.name)}">${['absent', 'sick', 'excused'].map(v => `<option value="${v}" ${v === (x.status || 'absent') ? 'selected' : ''}>${LABELS[v]}</option>`).join('')}</select>`}</li>`).join('')
      : '<li class="empty-state">Everyone is here</li>';
  }
  $('recent-list').innerHTML = recent.length
    ? recent.map(r => `<li><b>${esc(r.name)}</b>${badge(r.status)}<small>${esc(r.tap_time)}${r.class_name ? ', ' + esc(r.class_name) : ''}</small></li>`).join('')
    : '<li class="empty-state">No attendance on this date</li>';
}
$('absent-toggle').addEventListener('click', () => {
  const open = $('absent-panel').hidden;
  $('absent-panel').hidden = !open;
  $('absent-toggle').setAttribute('aria-expanded', open);
});
$('absent-list').addEventListener('change', async (e) => {
  const select = e.target;
  const name = select.closest('li').querySelector('b').textContent;
  select.blur();
  try {
    await saveEdit(`${name}: ${LABELS[select.value]}`, '/api/absence', 'PUT', {
      student_id: Number(select.dataset.student), day: overview.summary.date,
      class_id: Number($('overview-class').value) || null, status: select.value,
    });
  } catch (err) { showError(err); loadOverview(); }
});
$('overview-date').addEventListener('change', () => { $('overview-class').value = ''; loadOverview(); });
$('overview-class').addEventListener('change', loadOverview);

/* Stacked bars: on time + late = present. */
async function loadTrends() {
  let data;
  try { data = await api(`/api/trends?days=${$('trend-days').value}`); } catch (_) {
    $('trend-chart').innerHTML = '<div class="empty-state">The chart could not be loaded</div>'; return;
  }
  const max = Math.max(...data.map(x => x.present), 4);
  const step = [1, 2, 5, 10, 20, 25, 50, 100, 200, 500, 1000].find(x => max / x <= 4) || Math.ceil(max / 4);
  const top = Math.ceil(max / step) * step;
  const every = Math.ceil(data.length / (innerWidth < 760 ? 5 : 8));       // room for every label
  const lines = Array.from({ length: top / step + 1 }, (_, i) => i * step);
  const bar = (n, cls) => n ? `<div class="bar ${cls}" style="height:${n / top * 100}%"></div>` : '';
  $('trend-chart').innerHTML = `<div class="plot">${lines.map(v => `<div class="gridline" style="bottom:${v / top * 100}%"><span>${v}</span></div>`).join('')}
    <div class="columns">${data.map((x, i) => `<div class="column" tabindex="0" role="img" data-day="${x.day}" data-on="${x.on_time}" data-late="${x.late}"
      aria-label="${fmtDate(x.day)}: ${x.on_time} on time, ${x.late} late">${bar(x.late, 'late')}${bar(x.on_time, 'on-time')}
      ${(data.length - 1 - i) % every === 0 ? `<span class="column-label">${fmtDate(x.day, { day: 'numeric', month: 'short' })}</span>` : ''}</div>`).join('')}</div></div>`;
}
function chartTip(e) {
  const c = e.target.closest?.('.column');
  const tip = $('chart-tip');
  tip.hidden = !c;
  if (!c) return;
  tip.innerHTML = `<b>${fmtDate(c.dataset.day)}</b><i class="key on-time"></i>${c.dataset.on} on time<br><i class="key late"></i>${c.dataset.late} late`;
  const r = c.getBoundingClientRect();
  tip.style.left = Math.max(8, Math.min(innerWidth - tip.offsetWidth - 8, r.left + r.width / 2 - tip.offsetWidth / 2)) + 'px';
  tip.style.top = Math.max(8, r.top - tip.offsetHeight - 6) + 'px';
}
$('trend-chart').addEventListener('mouseover', chartTip);
$('trend-chart').addEventListener('focusin', chartTip);
$('trend-chart').addEventListener('mouseleave', () => { $('chart-tip').hidden = true; });
$('trend-chart').addEventListener('focusout', () => { $('chart-tip').hidden = true; });
$('trend-days').addEventListener('change', loadTrends);

/* ---------- live scans, reader status, card registration ---------- */
/* The same status is shown in the sidebar and in the phone menu. */
function setStatus(key, online, text, detail) {
  document.querySelectorAll(`[data-pulse="${key}"]`).forEach(x => x.classList.toggle('off', !online));
  document.querySelectorAll(`[data-text="${key}"]`).forEach(x => { x.textContent = text; });
  document.querySelectorAll(`[data-text="${key}-detail"]`).forEach(x => { x.textContent = detail; });
}
let lastEventAt;
let enrolActive = false;

async function loadLive() {
  let live;
  try { live = await api('/api/live'); } catch (_) { return; }

  const dev = live.devices.slice().sort((a, b) => a.seconds_ago - b.seconds_ago)[0];
  $('status-short').textContent = dev?.online ? 'Reader on' : 'Reader off';
  if (dev) setStatus('reader', dev.online, `Reader ${dev.device} is ${dev.online ? 'online' : 'offline'}`,
    dev.online ? `Seen ${dev.seconds_ago}s ago${dev.rssi != null ? `, signal ${dev.rssi} dBm` : ''}` : 'Check its power and the hotspot');
  else setStatus('reader', false, 'Waiting for reader', 'No signal from the ESP32 yet');

  $('live-list').innerHTML = live.events.length ? live.events.slice(0, 8).map(ev =>
    `<li><b>${esc(ev.name || 'Unregistered card')}</b>${badge(ev.status === 'ok' && ev.late ? 'late' : ev.status)}<small>${fmtClock(ev.at)}, card ${esc(ev.uid)}</small></li>`).join('')
    : '<li class="empty-state">Waiting for the first scan</li>';

  const newest = live.events[0];
  if (lastEventAt !== undefined && newest && newest.at !== lastEventAt) {
    if (newest.status === 'enrolled') toast(`Card registered to ${newest.name}`);
    if (currentView !== 'changes') refresh();
  }
  lastEventAt = newest?.at ?? null;

  if (live.enrol) {
    $('enrol-banner').innerHTML = `<span>Tap the new card for <b>${esc(live.enrol.name)}</b> on the reader. ${live.enrol.seconds_left}s left.</span><button class="button quiet small">Cancel</button>`;
    $('enrol-banner').querySelector('button').onclick = () => admin('/api/enrol', 'DELETE').then(loadLive, showError);
  } else if (enrolActive && currentView === 'students') loadStudents();
  enrolActive = Boolean(live.enrol);
  $('enrol-banner').hidden = !enrolActive;
}

async function checkHealth() {
  try {
    const h = await api('/api/health');
    const c = h.current_class;
    setStatus('db', true, 'Database connected', `Time zone ${h.timezone}`);
    $('now-line').innerHTML = c
      ? `Now: <b>${esc(c.name)}</b>, ${hm(c.start_time)} to ${hm(c.end_time)}. Late after <b>${hm(c.late_from)}</b>.`
      : `No class right now. Late after <b>${hm(h.late_after)}</b>.`;
    if (document.activeElement !== $('late-after')) $('late-after').value = hm(h.late_after);
  } catch (e) { setStatus('db', false, 'Database problem', 'Trying again every 15 seconds'); }
}

/* ---------- attendance ---------- */
let attendanceRows = [];
const filterParams = () => new URLSearchParams(Object.entries({
  start: $('start-date').value, end: $('end-date').value, status: $('status-filter').value, search: $('attendance-search').value.trim(),
}).filter(([, v]) => v));
async function loadAttendance() {
  try { attendanceRows = await api('/api/attendance?' + filterParams()); } catch (e) { toast(e.message); return; }
  const rows = attendanceRows;
  $('attendance-count').textContent = rows.length === 500 ? 'Newest 500 records' : plural(rows.length, 'record');
  $('attendance-body').innerHTML = rows.length ? rows.map(r => `<tr>
    <td><span class="name">${esc(r.name)}</span><small>${esc(r.student_no || 'No student ID')}</small></td>
    <td class="number">${fmtDate(r.attendance_date)}</td><td class="${r.class_name ? '' : 'hide-phone'}">${esc(r.class_name || '-')}</td><td class="number">${esc(r.tap_time || '-')}</td>
    <td>${badge(r.status)}</td><td class="hide-phone">${esc(r.device)}</td>
    <td class="actions">${rowButtons(r.id, 'record of ' + r.name)}</td></tr>`).join('') : emptyRow(7, 'No records match these filters');
}
$('attendance-body').addEventListener('click', (e) => {
  const b = e.target.closest('[data-edit], [data-del]');
  if (!b) return;
  const r = attendanceRows.find(x => x.id === Number(b.dataset.edit || b.dataset.del));
  if (b.dataset.edit) attendanceForm(r);
  else confirmDelete('Delete this record?', `The record of <b>${esc(r.name)}</b> on ${fmtDate(r.attendance_date)} will be removed.`, `/api/attendance/${r.id}`);
});
/* One form for both: with a record it edits, without one it adds. */
async function attendanceForm(record) {
  let students = [], classes;
  try {
    classes = await api('/api/classes');
    if (!record) students = await api('/api/students');
  } catch (e) { toast(e.message); return; }
  if (!record && !students.length) { toast('Add a student first'); return; }
  openForm({
    title: record ? 'Edit attendance' : 'Add attendance',
    body: `${record ? `<p>${esc(record.name)}</p>` : `<label class="field">Student<select id="at-student">${studentOptions(students)}</select></label>`}
      <div class="field-row"><label class="field">Date<input type="date" id="at-day" required max="${isoToday()}" value="${record ? record.attendance_date : isoToday()}"></label>
      <label class="field">Time<input type="time" step="1" id="at-time" required value="${record ? record.tap_time || '00:00:00' : fmtClock(new Date())}"></label></div>
      <label class="field">Class<select id="at-class"></select></label>
      <label class="field">Status<select id="at-status"><option value="">Decide from the time</option>${['on_time', 'late', 'sick', 'excused'].map(s => `<option value="${s}">${LABELS[s]}</option>`).join('')}</select></label>`,
    onSave: () => {
      const body = { day: $('at-day').value, tap_time: $('at-time').value, class_id: Number($('at-class').value) || null, status: $('at-status').value || null };
      return record ? saveEdit('Record updated', `/api/attendance/${record.id}`, 'PUT', body)
        : saveEdit('Record added', '/api/attendance', 'POST', { ...body, student_id: Number($('at-student').value) });
    },
  });
  const fillClasses = () => {
    $('at-class').innerHTML = '<option value="">No class</option>' + classes.filter(c => c.class_date === $('at-day').value)
      .map(c => `<option value="${c.id}">${esc(c.name)}, ${hm(c.start_time)} to ${hm(c.end_time)}</option>`).join('');
  };
  fillClasses();
  $('at-day').onchange = fillClasses;
  if (record) { $('at-status').value = record.status; $('at-class').value = record.class_id || ''; }
  // a new time or class can change late/on time, so let the server decide again
  $('at-time').oninput = $('at-class').onchange = () => { if (['on_time', 'late'].includes($('at-status').value)) $('at-status').value = ''; };
}
$('add-attendance-btn').addEventListener('click', () => attendanceForm());
['start-date', 'end-date', 'status-filter'].forEach(id => $(id).addEventListener('change', loadAttendance));
$('export-btn').addEventListener('click', () => { location.href = '/api/export.csv?' + filterParams(); });
const whenTypingStops = (id, fn) => { let t; $(id).addEventListener('input', () => { clearTimeout(t); t = setTimeout(fn, 250); }); };
whenTypingStops('attendance-search', loadAttendance);

/* ---------- classes ---------- */
let classRows = [];
async function loadClasses() {
  try { classRows = await api('/api/classes'); } catch (e) { toast(e.message); return; }
  $('classes-body').innerHTML = classRows.length ? classRows.map(c => `<tr>
    <td><span class="name">${esc(c.name)}</span> ${c.state === 'now' ? '<span class="status now">Now</span>' : c.state === 'ended' ? '<span class="status">Ended</span>' : ''}</td>
    <td class="number">${fmtDate(c.class_date)}</td><td class="number">${hm(c.start_time)} to ${hm(c.end_time)}</td>
    <td class="number" data-label="Late after">${esc(c.late_from)}</td><td class="number" data-label="Present">${c.present}</td>
    <td class="actions">${rowButtons(c.id, c.name)}</td></tr>`).join('') : emptyRow(6, 'No classes yet. Add one to take attendance per class.');
}
$('classes-body').addEventListener('click', (e) => {
  const b = e.target.closest('[data-edit], [data-del]');
  if (!b) return;
  const c = classRows.find(x => x.id === Number(b.dataset.edit || b.dataset.del));
  if (b.dataset.edit) classForm(c);
  else confirmDelete(`Delete ${c.name}?`, c.records ? `Its ${plural(c.records, 'attendance record')} will be deleted too.` : 'It has no attendance yet.', `/api/classes/${c.id}`);
});
function classForm(c) {
  openForm({
    title: c ? 'Edit class' : 'Add class',
    body: `<label class="field">Class name<input id="cl-name" required maxlength="80" placeholder="Embedded Systems" value="${esc(c?.name)}"></label>
      <label class="field">Date<input type="date" id="cl-date" required value="${c ? c.class_date : isoToday()}"></label>
      <div class="field-row"><label class="field">Starts<input type="time" id="cl-start" required value="${hm(c?.start_time)}"></label>
      <label class="field">Ends<input type="time" id="cl-end" required value="${hm(c?.end_time)}"></label></div>
      <label class="field">Minutes before a student is late<input type="number" id="cl-late" required min="0" max="240" value="${c ? c.late_minutes : 15}"></label>
      ${c?.records ? '<p>New times only apply to new taps. Records that already exist stay as they are.</p>' : ''}`,
    onSave: async () => {
      const body = { name: $('cl-name').value, class_date: $('cl-date').value, start_time: $('cl-start').value, end_time: $('cl-end').value, late_minutes: Number($('cl-late').value) };
      await (c ? saveEdit('Class updated', `/api/classes/${c.id}`, 'PUT', body) : saveEdit('Class added', '/api/classes', 'POST', body));
      checkHealth();
    },
  });
}
$('add-class-btn').addEventListener('click', () => classForm());
$('late-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  const value = $('late-after').value;
  $('late-after').blur();
  try { await saveEdit(`Late after ${value}`, '/api/settings', 'PUT', { late_after: value }); } catch (err) { showError(err); }
  checkHealth();
});

/* ---------- students ---------- */
let studentRows = [];
async function loadStudents() {
  try { studentRows = await api('/api/students?search=' + encodeURIComponent($('student-search').value.trim())); } catch (e) { toast(e.message); return; }
  $('student-count').textContent = plural(studentRows.length, 'student');
  $('students-body').innerHTML = studentRows.length ? studentRows.map(r => `<tr>
    <td><button class="name" data-open="${r.id}">${esc(r.name)}</button><small>${esc(r.student_no || 'No student ID')}</small></td>
    <td class="number"><b>${r.rate == null ? 'New' : r.rate + '%'}</b></td><td class="number" data-label="Late">${r.late_count}</td><td class="number" data-label="Absent">${r.absent_count}</td>
    <td>${r.cards.map(c => `<button class="card-chip uid ${c.active ? '' : 'disabled'}" data-card="${esc(c.uid)}" title="${c.active ? 'Manage card' : 'Disabled card'}">${esc(c.uid)}</button>`).join('')}<button class="text-button" data-addcard="${r.id}">Add card</button></td>
    <td class="actions">${rowButtons(r.id, r.name)}</td></tr>`).join('') : emptyRow(6, 'No students found');
}
$('students-body').addEventListener('click', (e) => {
  const b = e.target.closest('button');
  if (!b) return;
  const { open, card, addcard, edit, del } = b.dataset;
  const student = studentRows.find(r => card ? r.cards.some(c => c.uid === card) : r.id === Number(open || addcard || edit || del));
  if (open) openStudent(student.id);
  else if (card) cardMenu(student, student.cards.find(c => c.uid === card));
  else if (addcard) addCardForm(student);
  else if (edit) studentForm(student);
  else if (del) confirmDelete(`Delete ${student.name}?`, `This also deletes ${plural(student.attendance_count, 'attendance record')} and ${plural(student.cards.length, 'card')}.`, `/api/students/${student.id}`);
});
/* One form for both: with a student it edits, without one it adds. */
function studentForm(student) {
  openForm({
    title: student ? 'Edit student' : 'Add student',
    body: `<label class="field">Full name<input id="st-name" required maxlength="120" value="${esc(student?.name)}"></label>
      <label class="field">Student ID (optional)<input id="st-no" maxlength="40" value="${esc(student?.student_no)}"></label>`,
    onSave: () => {
      const body = { name: $('st-name').value, student_no: $('st-no').value };
      return student ? saveEdit('Student updated', `/api/students/${student.id}`, 'PUT', body) : saveEdit('Student added', '/api/students', 'POST', body);
    },
  });
}
function addCardForm(student) {
  openForm({
    title: `Add card for ${student.name}`,
    body: `<p>Press "Tap on reader", then hold the new card against the reader within 60 seconds.</p>
      <label class="field">Or type the card UID<input id="ac-uid" required placeholder="04A1B2C3" autocomplete="off"></label>`,
    save: 'Save UID',
    onSave: () => {
      const uid = $('ac-uid').value.replace(/[\s:-]/g, '').toUpperCase();
      if (!/^[0-9A-F]{4,20}$/.test(uid)) throw new Error('A UID has 4 to 20 characters, only 0-9 and A-F');
      return saveEdit('Card added', '/api/cards/assign', 'POST', { uid, student_id: student.id });
    },
    extra: [{ label: 'Tap on reader', run: async () => { await admin('/api/enrol', 'POST', { student_id: student.id, seconds: 60 }); closeModal(); loadLive(); } }],
  });
  modal.querySelector('[data-extra]').focus();
}
function cardMenu(student, card) {
  const url = `/api/cards/${encodeURIComponent(card.uid)}`;
  openForm({
    title: `Card ${card.uid}`,
    body: `<p>Belongs to ${esc(student.name)}. ${card.active ? 'It works on the reader.' : 'It is disabled, so the reader refuses it.'}</p>`,
    extra: [
      { label: card.active ? 'Disable' : 'Enable', run: () => saveEdit(card.active ? 'Card disabled' : 'Card enabled', url + '/active', 'POST', { active: !card.active }) },
      { label: 'Move', run: () => moveCardForm(student, card.uid, url) },
      { label: 'Remove', danger: true, run: () => saveEdit('Card removed', url, 'DELETE') },
    ],
  });
}
async function moveCardForm(owner, uid, url) {
  const students = await api('/api/students');
  openForm({
    title: `Move card ${uid}`, save: 'Move card',
    body: `<label class="field">New owner<select id="mc-student">${studentOptions(students, owner.id)}</select></label><p>Past attendance stays with ${esc(owner.name)}.</p>`,
    onSave: () => saveEdit('Card moved', url, 'PUT', { student_id: Number($('mc-student').value) }),
  });
}
whenTypingStops('student-search', loadStudents);
$('add-student-btn').addEventListener('click', () => studentForm());

/* ---------- one student ---------- */
let studentId = null;
function openStudent(id) {
  studentId = id;
  $('student-detail').innerHTML = '<div class="panel empty-state">Loading</div>';
  setView('student');
}
async function loadStudent() {
  let d;
  try { d = await api(`/api/students/${studentId}/history`); } catch (e) { toast(e.message); setView('students'); return; }
  const s = d.student;
  $('student-detail').innerHTML = `<article class="panel detail-head">
      <div class="donut" style="--rate:${s.rate ?? 0}"><strong>${s.rate == null ? 'New' : s.rate + '%'}</strong></div>
      <div><h2>${esc(s.name)}</h2><p>${esc(s.student_no || 'No student ID')}</p>
      <div class="tally">${['on_time', 'late', 'absent'].map(k => `<span class="status ${k}">${s[k]} ${LABELS[k].toLowerCase()}</span>`).join('')}<span class="status sick">${s.away} sick or excused</span></div></div></article>
    <article class="panel"><div class="panel-heading"><div><h2>History</h2><p>Sick and excused do not count toward the percentage.</p></div></div>
      <div class="table-wrap"><table><thead><tr><th>Date</th><th>Class</th><th>Time</th><th>Status</th></tr></thead><tbody>${d.history.length
        ? d.history.map(h => `<tr><td class="number">${fmtDate(h.day)}</td><td class="${h.class_name ? '' : 'hide-phone'}">${esc(h.class_name || '-')}</td><td class="number ${h.tap_time ? '' : 'hide-phone'}">${esc(h.tap_time || '-')}</td><td>${badge(h.status)}</td></tr>`).join('')
        : emptyRow(4, 'Nothing yet. The first tap will show up here.')}</tbody></table></div></article>`;
}

/* ---------- unknown cards ---------- */
async function loadUnknown() {
  let rows;
  try { rows = await api('/api/unknown'); } catch (e) { toast(e.message); return; }
  $('unknown-count').textContent = plural(rows.length, 'unknown card');
  $('unknown-body').innerHTML = rows.length ? rows.map(r => `<tr>
    <td class="uid">${esc(r.uid)}</td><td class="number" data-label="Scans">${r.scans}</td><td class="number">${fmtDateTime(r.last_seen)}</td><td class="hide-phone">${esc(r.device)}</td>
    <td class="actions">${r.registered_to ? `Now belongs to ${esc(r.registered_to)}` : `<button class="button quiet small" data-assign="${esc(r.uid)}">Assign</button>`} <button class="text-button" data-dismiss="${esc(r.uid)}">Dismiss</button></td></tr>`).join('')
    : emptyRow(5, 'No unknown cards');
}
$('unknown-body').addEventListener('click', async (e) => {
  const { assign, dismiss } = e.target.closest('button')?.dataset || {};
  try {
    if (dismiss) await saveEdit('Card dismissed', `/api/unknown/${encodeURIComponent(dismiss)}`, 'DELETE');
    if (assign) {
      const students = await api('/api/students');
      openForm({
        title: `Assign card ${assign}`, save: 'Assign',
        body: `<label class="field">Student<select id="as-student">${studentOptions(students)}</select></label>`,
        onSave: () => saveEdit('Card assigned', '/api/cards/assign', 'POST', { uid: assign, student_id: Number($('as-student').value) }),
      });
    }
  } catch (err) { showError(err); }
});

/* ---------- undo and backup ---------- */
async function loadChanges() {
  let rows;
  try { rows = await admin('/api/changes', 'GET'); } catch (e) {
    $('changes-list').innerHTML = '<li class="empty-state">The admin key is needed to see changes.<br><button class="button quiet" id="unlock-btn">Enter key</button></li>';
    $('unlock-btn').onclick = loadChanges;
    showError(e);
    return;
  }
  $('changes-list').innerHTML = rows.length ? rows.map(c => `<li><div><b>${esc(c.summary)}</b><small>${fmtDateTime(c.at)}</small></div>
    ${c.undone_at ? '<span class="status">Undone</span>' : `<button class="button quiet small" data-undo="${c.id}">${icon('arrow-u-up-left')}Undo</button>`}</li>`).join('')
    : '<li class="empty-state">No changes yet</li>';
}
$('changes-list').addEventListener('click', (e) => { const b = e.target.closest('[data-undo]'); if (b) undo(b.dataset.undo); });
function downloadBackup(data, name) {
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([JSON.stringify(data)], { type: 'application/json' }));
  a.download = `${name}-${isoToday()}-${fmtClock(new Date()).replaceAll(':', '')}.json`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 10000);
}
$('backup-btn').addEventListener('click', async () => {
  try {
    downloadBackup(await admin('/api/backup', 'GET'), 'attendance-backup');
    toast('Backup downloaded');
  } catch (e) { showError(e); }
});

/* Reads the file, shows what would change, and only replaces the data after a confirmation. */
async function restoreForm(file) {
  const notBackup = 'This is not a backup file from this website';
  let backup, now;
  try {
    try { backup = JSON.parse(await file.text()); } catch (_) { throw new Error(notBackup); }
    if (!Array.isArray(backup?.tables?.students)) throw new Error(notBackup);
    now = await admin('/api/backup', 'GET');
  } catch (e) { showError(e); return; }
  const count = (b, t) => b.tables[t]?.length ?? 0;
  const rows = [['students', 'Students'], ['cards', 'Cards'], ['classes', 'Classes'], ['attendance', 'Attendance records']];
  openForm({
    title: 'Replace all data?', save: 'Replace all data', danger: true,
    body: `<p>${esc(file.name)}${backup.created_at ? `<br>Made on ${esc(fmtDateTime(backup.created_at))}` : ''}</p>
      <table><thead><tr><th></th><th>Now</th><th>In this backup</th></tr></thead><tbody>${rows.map(([t, label]) =>
        `<tr><td>${label}</td><td class="number">${count(now, t)}</td><td class="number"><b>${count(backup, t)}</b></td></tr>`).join('')}</tbody></table>
      <p class="warning">Everything added after this backup will be gone, and the list of recent changes is emptied. A copy of the current data is downloaded first, so you can go back.</p>`,
    onSave: async () => {
      downloadBackup(await admin('/api/backup', 'GET'), 'before-restore');
      await admin('/api/restore', 'POST', backup);
      closeModal();
      toast('Backup restored');
      refresh(); checkHealth();
    },
  });
}
$('restore-file').addEventListener('change', (e) => {
  const file = e.target.files[0];
  e.target.value = '';                               // so the same file can be chosen again
  if (file) restoreForm(file);
});
// A file dropped beside the box would make the browser leave the page, so stop that everywhere.
['dragover', 'drop'].forEach(type => document.addEventListener(type, (e) => {
  e.preventDefault();
  const zone = e.target.closest?.('#drop-zone');
  $('drop-zone').classList.toggle('over', type === 'dragover' && Boolean(zone));
  if (type === 'drop' && zone && e.dataTransfer.files[0]) restoreForm(e.dataTransfer.files[0]);
}));

/* ---------- start ---------- */
showThemeIcon();
$('today-label').textContent = fmtDate(isoToday());
$('overview-date').value = $('end-date').value = isoToday();
$('start-date').value = isoDate(new Date(Date.now() - 30 * 86400000));

checkHealth(); loadOverview(); loadTrends(); loadLive();
setInterval(loadLive, 3000);                                   // live scans + reader status
setInterval(() => { checkHealth(); if (currentView === 'overview') loadOverview(); }, 15000);
setInterval(() => { if (currentView === 'overview') loadTrends(); }, 60000);
