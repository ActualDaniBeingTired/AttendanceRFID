/* Attendance RFID dashboard (plain JavaScript, no build step) */
const $ = (id) => document.getElementById(id);
const TZ = 'Asia/Jakarta';

const isoToday = () => new Date().toLocaleDateString('en-CA', { timeZone: TZ });
const fmtDate = (v) => v ? new Date(String(v).slice(0, 10) + 'T00:00:00').toLocaleDateString('id-ID', { day: '2-digit', month: 'short', year: 'numeric' }) : '—';
const fmtClock = (v) => v ? new Date(v).toLocaleTimeString('id-ID', { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false, timeZone: TZ }) : '—';
const fmtDateTime = (v) => v ? `${fmtDate(new Date(v).toLocaleDateString('en-CA', { timeZone: TZ }))} · ${fmtClock(v)}` : '—';
const initials = (name = '') => name.split(' ').filter(Boolean).slice(0, 2).map(x => x[0]).join('').toUpperCase();
const esc = (s = '') => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const statusBadge = (s) => `<span class="status ${s}">${s === 'late' ? 'Late' : s === 'on_time' ? 'On time' : 'Unknown'}</span>`;
const studentCell = (name) => `<div class="student-cell"><span class="student-avatar">${esc(initials(name))}</span>${esc(name)}</div>`;

async function api(url, opts) {
  const r = await fetch(url, opts);
  if (!r.ok) {
    let msg = r.statusText;
    try { const j = await r.json(); msg = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail); } catch (_) {}
    throw new Error(msg);
  }
  return (r.headers.get('content-type') || '').includes('json') ? r.json() : r.text();
}

let toastTimer;
function toast(msg) {
  const el = $('toast');
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove('show'), 3200);
}

/* ---------- admin actions (they ask for ADMIN_KEY once per browser tab) ---------- */
let adminKey = sessionStorage.getItem('adminKey') || '';
async function admin(url, method = 'POST', body) {
  if (!adminKey) {
    const k = prompt('Admin key (ADMIN_KEY in server/.env):');
    if (!k) throw new Error('Cancelled');
    adminKey = k.trim();
  }
  try {
    const res = await api(url, {
      method,
      headers: { 'Content-Type': 'application/json', 'X-Admin-Key': adminKey },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    sessionStorage.setItem('adminKey', adminKey);
    return res;
  } catch (e) {
    if (/wrong admin key/i.test(e.message)) { adminKey = ''; sessionStorage.removeItem('adminKey'); }
    throw e;
  }
}
const attempt = async (fn) => { try { await fn(); } catch (e) { if (e.message !== 'Cancelled') toast(e.message); } };

/* ---------- modal ---------- */
function openModal(html) { $('modal-box').innerHTML = html; $('modal').hidden = false; }
function closeModal() { $('modal').hidden = true; $('modal-box').innerHTML = ''; }
$('modal').addEventListener('click', (e) => { if (e.target === $('modal')) closeModal(); });
document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeModal(); });

/* ---------- navigation ---------- */
const TITLES = { overview: 'Dashboard Overview', attendance: 'Attendance Records', students: 'Student Directory', unknown: 'Unknown RFID Cards' };
let currentView = 'overview';
function setView(view) {
  currentView = view;
  document.querySelectorAll('.view').forEach(x => x.classList.toggle('active', x.id === `view-${view}`));
  document.querySelectorAll('.nav-item').forEach(x => x.classList.toggle('active', x.dataset.view === view));
  $('page-title').textContent = TITLES[view];
  if (view === 'overview') { loadOverview(); loadTrends(); }
  if (view === 'attendance') loadAttendance();
  if (view === 'students') loadStudents();
  if (view === 'unknown') loadUnknown();
}
document.querySelectorAll('.nav-item').forEach(b => b.addEventListener('click', () => setView(b.dataset.view)));
document.querySelectorAll('[data-goto]').forEach(b => b.addEventListener('click', () => setView(b.dataset.goto)));

/* ---------- overview ---------- */
async function loadOverview() {
  const selected = $('overview-date').value;
  try {
    const d = await api(selected ? `/api/dashboard?day=${selected}` : '/api/dashboard');
    const s = d.summary;
    if (!selected) $('overview-date').value = s.date;
    $('total-students').textContent = s.total_students;
    $('present-count').textContent = s.present;
    $('late-count').textContent = s.late;
    $('absent-count').textContent = s.absent;
    $('ontime-caption').textContent = `${s.on_time} on time`;
    $('rate-value').textContent = `${s.attendance_rate}%`;
    $('rate-donut').style.background = `conic-gradient(#16a477 ${s.attendance_rate * 3.6}deg,#e9edf4 0deg)`;
    $('rate-present').textContent = s.present;
    $('rate-absent').textContent = s.absent;
    $('recent-body').innerHTML = d.recent.length
      ? d.recent.map(r => `<tr><td>${studentCell(r.name)}</td><td>${esc(r.student_no)}</td><td class="uid">${esc(r.uid || '—')}</td><td>${esc(r.tap_time)}</td><td>${esc(r.device)}</td><td>${statusBadge(r.status)}</td></tr>`).join('')
      : '<tr><td colspan="6" class="empty-state">No attendance records for this date.</td></tr>';
  } catch (e) { toast('Dashboard error: ' + e.message); }
}

async function loadTrends() {
  try {
    const data = await api(`/api/trends?days=${$('trend-days').value}`);
    const max = Math.max(...data.map(x => Number(x.present)), 1);
    const step = Math.ceil(data.length / 15);
    $('trend-chart').innerHTML = data.map((x, i) => {
      const day = Number(String(x.day).slice(8, 10));
      return `<div class="bar-group" title="${fmtDate(x.day)}: ${x.present} present, ${x.late} late">
        <div class="bar" style="height:${Math.max(2, x.present / max * 100)}%"></div>
        <div class="bar late" style="height:${Math.max(2, x.late / max * 100)}%"></div>
        <span class="bar-label">${i % step === 0 ? day : ''}</span></div>`;
    }).join('');
  } catch (e) { $('trend-chart').innerHTML = '<div class="empty-state">Unable to load trend data.</div>'; }
}

/* ---------- live scans, reader status, enrol banner ---------- */
const CHIP = {
  ok: ['ok', 'Present'], duplicate: ['dup', 'Already recorded'], unknown: ['unk', 'Unknown card'],
  disabled: ['unk', 'Card disabled'], enrolled: ['enr', 'Card registered'],
};
let lastEventAt = null;
let enrolActive = false;

async function loadLive() {
  let live;
  try { live = await api('/api/live'); } catch (_) { return; }

  // reader status (sidebar)
  const dev = live.devices.slice().sort((a, b) => a.seconds_ago - b.seconds_ago)[0];
  if (!dev) {
    $('reader-status').textContent = 'Waiting for reader...';
    $('reader-label').textContent = 'No signal from the ESP32 yet';
    $('reader-pulse').classList.add('off');
  } else {
    $('reader-status').textContent = `${dev.device}: ${dev.online ? 'online' : 'offline'}`;
    $('reader-label').textContent = `${dev.ip ? dev.ip + ' · ' : ''}${dev.rssi != null ? dev.rssi + ' dBm · ' : ''}seen ${dev.seconds_ago}s ago`;
    $('reader-pulse').classList.toggle('off', !dev.online);
  }

  // live list
  $('live-count').textContent = `${live.events.length} EVENTS`;
  $('live-list').innerHTML = live.events.length ? live.events.map(ev => {
    const [cls, label] = ev.status === 'ok' && ev.late ? ['late', 'Present · late'] : (CHIP[ev.status] || ['unk', ev.status]);
    return `<li><span class="chip ${cls}">${esc(label)}</span><b>${esc(ev.name || 'Unregistered card')}</b><span class="uid">${esc(ev.uid)}</span><span class="muted">${esc(ev.device)} · ${fmtClock(ev.at)}</span></li>`;
  }).join('') : '<li class="empty-state">Waiting for the first scan...</li>';

  // react to new events
  const newest = live.events[0];
  if (newest && lastEventAt && newest.at !== lastEventAt) {
    if (newest.status === 'enrolled') toast(`Card ${newest.uid} registered to ${newest.name}`);
    if (currentView === 'overview') loadOverview();
    if (currentView === 'attendance') loadAttendance();
    if (currentView === 'students') loadStudents();
    if (currentView === 'unknown') loadUnknown();
  }
  if (newest) lastEventAt = newest.at;

  // enrol banner
  const banner = $('enrol-banner');
  if (live.enrol) {
    enrolActive = true;
    banner.hidden = false;
    banner.innerHTML = `<span><b>Waiting for a new card</b> for ${esc(live.enrol.name)}. Tap it on the reader (${live.enrol.seconds_left}s left)</span><button class="secondary-button" id="enrol-cancel">Cancel</button>`;
    $('enrol-cancel').onclick = () => attempt(async () => { await admin('/api/enrol', 'DELETE'); loadLive(); });
  } else {
    if (enrolActive) { loadStudents(); }
    enrolActive = false;
    banner.hidden = true;
  }
}

async function checkHealth() {
  try {
    const h = await api('/api/health');
    $('system-status').textContent = 'Database connected';
    $('db-label').textContent = `Late after ${h.late_after.slice(0, 5)} · ${h.timezone}`;
    $('db-pulse').classList.remove('off');
    $('late-caption').textContent = `Arrived after ${h.late_after.slice(0, 5)}`;
  } catch (e) {
    $('system-status').textContent = 'Connection issue';
    $('db-label').textContent = 'Check DATABASE_URL in server/.env';
    $('db-pulse').classList.add('off');
  }
}

/* ---------- attendance ---------- */
function filterParams() {
  return new URLSearchParams({
    start: $('start-date').value || '', end: $('end-date').value || '',
    status: $('status-filter').value, search: $('attendance-search').value,
  });
}
async function loadAttendance() {
  try {
    const rows = await api('/api/attendance?' + filterParams());
    $('attendance-count').textContent = `${rows.length} records found`;
    $('attendance-body').innerHTML = rows.length ? rows.map(r => `<tr>
      <td>${studentCell(r.name)}</td><td>${esc(r.student_no)}</td><td class="uid">${esc(r.uid || '—')}</td>
      <td>${fmtDate(r.attendance_date)}</td><td>${esc(r.tap_time)}</td><td>${esc(r.device)}</td><td>${statusBadge(r.status)}</td>
      <td><button class="icon-button" title="Delete this record" data-del="${r.id}" data-name="${esc(r.name)}">🗑</button></td></tr>`).join('')
      : '<tr><td colspan="8" class="empty-state">No records found.</td></tr>';
  } catch (e) { toast('Attendance error: ' + e.message); }
}
$('attendance-body').addEventListener('click', (e) => {
  const b = e.target.closest('[data-del]');
  if (!b) return;
  if (!confirm(`Delete the attendance record of ${b.dataset.name}?`)) return;
  attempt(async () => { await admin(`/api/attendance/${b.dataset.del}`, 'DELETE'); toast('Record deleted'); loadAttendance(); loadOverview(); });
});
$('apply-filter').addEventListener('click', loadAttendance);
$('attendance-search').addEventListener('keydown', (e) => { if (e.key === 'Enter') loadAttendance(); });
$('export-btn').addEventListener('click', () => { window.location.href = '/api/export.csv?' + filterParams(); });

/* ---------- students ---------- */
async function loadStudents() {
  try {
    const rows = await api('/api/students?search=' + encodeURIComponent($('student-search').value));
    $('student-count').textContent = `${rows.length} students`;
    $('students-body').innerHTML = rows.length ? rows.map(r => {
      const chips = r.cards.length
        ? r.cards.map(c => `<button class="card-chip ${c.active ? '' : 'disabled'}" data-card="${esc(c.uid)}" data-active="${c.active}" title="${c.active ? 'Active' : 'Disabled'}: click to manage">${esc(c.uid)}${c.active ? '' : ' (off)'}</button>`).join(' ')
        : '<span class="status unknown">No card</span>';
      return `<tr><td>${studentCell(r.name)}</td><td>${esc(r.student_no)}</td><td>${chips}</td><td>${r.attendance_count}</td><td>${r.late_count}</td>
        <td><button class="secondary-button" data-enrol="${r.id}" data-name="${esc(r.name)}">+ Add card</button></td></tr>`;
    }).join('') : '<tr><td colspan="6" class="empty-state">No students found.</td></tr>';
  } catch (e) { toast('Students error: ' + e.message); }
}
$('students-body').addEventListener('click', (e) => {
  const enrol = e.target.closest('[data-enrol]');
  if (enrol) {
    attempt(async () => {
      await admin('/api/enrol', 'POST', { student_id: Number(enrol.dataset.enrol), seconds: 60 });
      toast(`Tap the new card for ${enrol.dataset.name} on the reader`);
      loadLive();
    });
    return;
  }
  const chip = e.target.closest('[data-card]');
  if (chip) cardMenu(chip.dataset.card, chip.dataset.active === 'true');
});
function cardMenu(uid, active) {
  openModal(`<h3>Card ${esc(uid)}</h3><p class="muted">${active ? 'This card is active.' : 'This card is disabled and will be refused.'}</p>
    <div class="modal-actions"><button class="secondary-button" id="m-toggle">${active ? 'Disable card' : 'Enable card'}</button>
    <button class="danger-button" id="m-remove">Remove card</button><button class="text-button" id="m-close">Close</button></div>`);
  $('m-close').onclick = closeModal;
  $('m-toggle').onclick = () => attempt(async () => { await admin(`/api/cards/${encodeURIComponent(uid)}/active`, 'POST', { active: !active }); closeModal(); loadStudents(); });
  $('m-remove').onclick = () => { if (!confirm(`Remove card ${uid}? It will become an unknown card again.`)) return;
    attempt(async () => { await admin(`/api/cards/${encodeURIComponent(uid)}`, 'DELETE'); closeModal(); loadStudents(); }); };
}
$('student-search').addEventListener('input', () => { clearTimeout(window.studentTimer); window.studentTimer = setTimeout(loadStudents, 250); });
$('add-student-btn').addEventListener('click', () => {
  openModal(`<h3>Add student</h3>
    <label class="field">Full name<input id="ns-name" placeholder="e.g. Budi Santoso" autofocus></label>
    <label class="field">Student ID (optional)<input id="ns-no" placeholder="e.g. 2024033"></label>
    <div class="modal-actions"><button class="primary-button" id="ns-save">Save</button><button class="text-button" id="ns-cancel">Cancel</button></div>`);
  $('ns-cancel').onclick = closeModal;
  $('ns-save').onclick = () => {
    const name = $('ns-name').value.trim();
    if (!name) { toast('Please enter a name'); return; }
    attempt(async () => { await admin('/api/students', 'POST', { name, student_no: $('ns-no').value.trim() }); closeModal(); toast('Student added'); loadStudents(); });
  };
});

/* ---------- unknown cards ---------- */
async function loadUnknown() {
  try {
    const rows = await api('/api/unknown');
    $('unknown-count').textContent = `${rows.length} unknown cards`;
    $('unknown-body').innerHTML = rows.length ? rows.map(r => `<tr>
      <td class="uid">${esc(r.uid)}</td><td>${r.scans}</td><td>${fmtDateTime(r.last_seen)}</td><td>${esc(r.device)}</td>
      <td>${r.registered_to ? `<span class="status on_time">Registered to ${esc(r.registered_to)}</span>` : '<span class="status unknown">Not registered</span>'}</td>
      <td>${r.registered_to ? '' : `<button class="secondary-button" data-assign="${esc(r.uid)}">Assign</button> `}<button class="text-button" data-dismiss="${esc(r.uid)}">Dismiss</button></td></tr>`).join('')
      : '<tr><td colspan="6" class="empty-state">No unknown cards found.</td></tr>';
  } catch (e) { toast('Unknown cards error: ' + e.message); }
}
$('unknown-body').addEventListener('click', async (e) => {
  const a = e.target.closest('[data-assign]');
  const d = e.target.closest('[data-dismiss]');
  if (d) { attempt(async () => { await admin(`/api/unknown/${encodeURIComponent(d.dataset.dismiss)}`, 'DELETE'); loadUnknown(); }); return; }
  if (!a) return;
  const uid = a.dataset.assign;
  let students = [];
  try { students = await api('/api/students'); } catch (err) { toast(err.message); return; }
  students.sort((x, y) => (x.cards.length - y.cards.length) || x.name.localeCompare(y.name));
  openModal(`<h3>Assign card ${esc(uid)}</h3>
    <label class="field">Student<select id="as-student">${students.map(s => `<option value="${s.id}">${esc(s.name)}${s.student_no ? ' (' + esc(s.student_no) + ')' : ''}${s.cards.length ? ' · has ' + s.cards.length + ' card' : ''}</option>`).join('')}</select></label>
    <div class="modal-actions"><button class="primary-button" id="as-save">Assign</button><button class="text-button" id="as-cancel">Cancel</button></div>`);
  $('as-cancel').onclick = closeModal;
  $('as-save').onclick = () => attempt(async () => {
    await admin('/api/cards/assign', 'POST', { uid, student_id: Number($('as-student').value) });
    closeModal(); toast('Card assigned'); loadUnknown();
  });
});

/* ---------- start ---------- */
$('today-label').textContent = new Date().toLocaleDateString('id-ID', { weekday: 'short', day: '2-digit', month: 'short', year: 'numeric', timeZone: TZ });
$('overview-date').addEventListener('change', loadOverview);
$('trend-days').addEventListener('change', loadTrends);
$('start-date').value = new Date(Date.now() - 30 * 86400000).toLocaleDateString('en-CA', { timeZone: TZ });
$('end-date').value = isoToday();

checkHealth(); loadOverview(); loadTrends(); loadLive();
setInterval(loadLive, 3000);                                   // live scans + reader status
setInterval(() => { checkHealth(); if (currentView === 'overview') loadOverview(); }, 15000);
setInterval(() => { if (currentView === 'overview') loadTrends(); }, 60000);
