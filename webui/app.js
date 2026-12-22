'use strict';
const $ = id => document.getElementById(id);
const all = q => [...document.querySelectorAll(q)];
const DIGITS = {v: 2, a: 3, w: 2}, UNIT = {v: 'V', a: 'A', w: 'W'}, MIN_SPAN = {v: 0.5, a: 0.1, w: 1};
const SAVED = ['address', 'amps', 'max_current', 'max_power', 'max_temp', 'seconds', 'step', 'start', 'deadband', 'min_voltage'];
const ABOUT = {
  monitor: 'Records readings about once a second. Does not touch the load.',
  mppt: 'Finds the point of maximum power. Set the device to CC mode first. The load turns off when the test stops.',
};
let state = {connected: false, mode: 'idle', stats: {}}, points = [], run = -1, busy = '', hoverT = null;

// ---- settings ------------------------------------------------------------

try {
  const saved = JSON.parse(localStorage.getItem('dl24p') || '{}');
  for (const id of SAVED) if (id in saved) $(id).value = saved[id];
} catch { /* storage unavailable: defaults are fine */ }

function save() {
  try { localStorage.setItem('dl24p', JSON.stringify(Object.fromEntries(SAVED.map(id => [id, $(id).value])))); } catch { /* same */ }
}
document.addEventListener('change', save);

// ---- actions -------------------------------------------------------------

function showError(text) {
  $('error').hidden = !text;
  $('error').firstElementChild.textContent = text;
}

async function act(name, extra = {}) {
  const urgent = name === 'off' || name === 'stop';
  if (busy && !urgent) return null;
  const body = {buttons: $('buttons').checked, ...extra};
  for (const id of SAVED) body[id] ??= $(id).value.trim();
  busy = name; showError(''); controls();
  try {
    const r = await fetch('/api/' + name, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
    const j = await r.json();
    if (!j.ok) { showError(j.error); return null; }
    return j;
  } catch {
    showError('The program is not responding. If the load is on, turn it off on the device.');
    return null;
  } finally {
    busy = ''; controls();
  }
}

async function connect(address) {
  $('address').value = address; save();
  if (await act('connect', {address})) await act('monitor'); // live graph right away
}

all('[data-act]').forEach(b => b.onclick = () => act(b.dataset.act));
$('error').lastElementChild.onclick = () => showError('');
$('manual').onsubmit = e => { e.preventDefault(); connect($('address').value.trim()); };
$('current').onsubmit = e => { e.preventDefault(); act('current'); };
all('[data-step]').forEach(b => b.onclick = () => {
  const now = parseFloat($('amps').value.replace(',', '.')) || 0;
  $('amps').value = +Math.min(25, Math.max(0, now + +b.dataset.step)).toFixed(2); save();
});
$('scan').onclick = async () => {
  $('devices').replaceChildren();
  const found = await act('scan');
  if (!found) return;
  if (!found.devices.length) return showError('No devices found. Check that the DL24P is on and not connected to a phone.');
  $('devices').replaceChildren(...found.devices.map(([address, name]) => {
    const li = document.createElement('li'), b = document.createElement('button'), s = document.createElement('small');
    s.textContent = address; b.append('Connect to ' + name, s); b.onclick = () => connect(address);
    li.append(b); return li;
  }));
};

const picked = name => document.querySelector(`[name=${name}]:checked`).value;
function stamp() {
  const d = new Date(), p = n => String(n).padStart(2, '0');
  return `dl24p-${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}-${p(d.getHours())}${p(d.getMinutes())}.csv`;
}
function testType() {
  $('about').textContent = ABOUT[picked('test')];
  $('mppt-fields').hidden = picked('test') !== 'mppt';
  controls();
}
all('[name=test]').forEach(r => r.onchange = testType); testType();
$('save').onchange = () => { $('csv').hidden = !$('save').checked; if ($('save').checked) $('csv').value = stamp(); };
$('run').onclick = () => {
  if ($('save').checked && !$('csv').value.trim()) return showError('Enter a file name for the CSV file.');
  act(picked('test'), {csv: $('save').checked ? $('csv').value.trim() : ''});
};
$('export').onclick = async () => {
  const saved = await act('export');
  if (saved) { $('export').textContent = 'Saved to Downloads'; $('export').title = saved.path; setTimeout(() => $('export').textContent = 'Export CSV', 3000); }
};

// ---- status --------------------------------------------------------------

function clock(s) {
  s = Math.floor(s); const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60, p = n => String(n).padStart(2, '0');
  return h ? `${h}:${p(m)}:${p(s % 60)}` : `${m}:${p(s % 60)}`;
}

function controls() {
  const on = state.connected, running = state.mode !== 'idle';
  $('disconnected').hidden = on; $('connected').hidden = !on;
  $('scan').textContent = busy === 'scan' ? 'Scanning…' : 'Scan for devices';
  all('#scan, #manual button, #devices button').forEach(b => b.disabled = !!busy);
  all('[data-act=disconnect], #on, #run').forEach(b => b.disabled = !on || !!busy);
  $('set').disabled = !on || !!busy || state.direct === false;
  $('nodirect').hidden = state.direct !== false;
  $('off').disabled = !on; $('stop').disabled = !on || !running; // never blocked by another action
  $('off').textContent = busy === 'off' ? 'Turning off…' : 'Turn load off';
  $('run').textContent = state.mode.toLowerCase() === picked('test') ? 'Restart' : 'Start';
  $('conn').textContent = busy === 'connect' ? 'Connecting…' : on ? 'Connected' : 'Not connected';
  $('conn').classList.toggle('live', on);
}

function render() {
  const r = state.reading, s = state.stats, last = points.at(-1);
  controls();
  $('demo').hidden = !state.demo;
  $('alarm').hidden = !state.alarm; $('alarm').textContent = state.alarm;
  $('mode').textContent = state.mode === 'idle' ? '' : `${state.mode} running${state.csv ? ', saving to ' + state.csv.split(/[\\/]/).pop() : ''}`;
  $('mode').title = state.csv || '';
  $('device-address').textContent = state.address;
  $('drawing').textContent = !r ? 'No reading' : r.drawing ? 'Drawing current' : 'Not drawing current';
  $('drawing').className = 'state' + (r?.drawing ? ' live hot' : '');
  $('s-temp').textContent = r ? r.temp + ' °C' : '–';
  $('s-peak').textContent = s.peak ? `${s.peak.w.toFixed(2)} W at ${s.peak.v.toFixed(2)} V` : '–';
  $('s-wh').textContent = last ? s.wh.toFixed(3) + ' Wh' : '–';
  $('s-ah').textContent = last ? (s.ah * 1000).toFixed(1) + ' mAh' : '–';
  $('s-time').textContent = last ? clock(last.t) : '–';
  // While MPPT runs, its own samples are finer and newer than the 1 Hz report.
  const live = r && state.mode === 'MPPT' && last ? last : r;
  all('.strip').forEach(el => {
    const k = el.dataset.key;
    el.querySelector('b').textContent = live ? live[k].toFixed(DIGITS[k]) : '–';
  });
  $('export').disabled = !points.length;
  const text = state.log.join('\n');
  if ($('log').textContent !== text) {
    $('log').textContent = text; $('log').scrollTop = 1e9; $('last').textContent = state.log.at(-1) || '';
  }
  draw();
}

async function refresh() {
  try {
    const s = await (await fetch(`/api/status?run=${run}&since=${points.at(-1)?.i ?? -1}`)).json();
    if (s.run !== run) { points = []; run = s.run; hoverT = null; }
    points.push(...s.chart); if (points.length > 7200) points.splice(0, points.length - 7200);
    if (s.direct === false && state.direct !== false) $('buttons').checked = true;
    state = s; render();
  } catch {
    state = {...state, connected: false, reading: null, mode: 'idle'}; controls();
    $('conn').textContent = 'Program is not running'; $('mode').textContent = '';
    all('.strip b').forEach(b => b.textContent = '–'); $('drawing').textContent = 'No reading'; $('drawing').className = 'state';
  }
  setTimeout(refresh, 500);
}

// ---- charts --------------------------------------------------------------

function svg(tag, attrs, text) {
  const e = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const k in attrs) e.setAttribute(k, attrs[k]);
  if (text != null) e.textContent = text;
  return e;
}
function ticks(lo, hi, n) {
  const raw = (hi - lo) / n, mag = 10 ** Math.floor(Math.log10(raw)), step = [1, 2, 5, 10].find(m => m * mag >= raw) * mag;
  const out = []; for (let i = Math.floor(lo / step + 1e-9); i <= Math.ceil(hi / step - 1e-9); i++) out.push(i * step);
  return {out, digits: Math.max(0, -Math.floor(Math.log10(step) + 1e-9))};
}
function timeTicks(lo, hi, n) {
  const step = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 14400].find(s => (hi - lo) / s <= n) || 28800;
  const out = []; for (let t = Math.ceil(lo / step) * step; t <= hi; t += step) out.push(t);
  return out;
}
function bounds(values, minSpan) {
  let lo = Infinity, hi = -Infinity;
  for (const x of values) { if (x < lo) lo = x; if (x > hi) hi = x; }
  if (hi - lo < minSpan) { const mid = (lo + hi) / 2; lo = mid - minSpan / 2; hi = mid + minSpan / 2; }
  if (lo < 0) { hi -= lo; lo = 0; }
  return [lo, hi];
}

const PAD = {l: 46, r: 18, t: 14, b: 22};
let shown = [], xOf = null, tOf = null;

function draw() {
  const range = +$('range').value, end = points.at(-1)?.t ?? 0;
  shown = range ? points.filter(p => p.t >= end - range) : points;
  const view = picked('view');
  if (view === 'time') all('.strip').forEach(drawStrip);
  else if (view === 'curve') drawCurve();
  else drawTable();
}

function drawStrip(el) {
  const k = el.dataset.key, s = el.querySelector('svg'), W = s.clientWidth, H = s.clientHeight, note = el.querySelector('small');
  s.replaceChildren(); note.textContent = '';
  if (shown.length < 2) {
    if (k === 'v') s.append(svg('text', {x: PAD.l, y: H / 2, class: 'empty'}, state.connected ? 'Start a test to record readings.' : 'Connect to a device to see live readings.'));
    return;
  }
  const values = shown.map(p => p[k]), y = ticks(...bounds(values, MIN_SPAN[k]), 3), lo = y.out[0], hi = y.out.at(-1);
  const t0 = shown[0].t, t1 = shown.at(-1).t;
  xOf = t => PAD.l + (t - t0) / (t1 - t0 || 1) * (W - PAD.l - PAD.r);
  tOf = x => t0 + (x - PAD.l) / (W - PAD.l - PAD.r) * (t1 - t0);
  const Y = v => H - PAD.b - (v - lo) / (hi - lo) * (H - PAD.t - PAD.b);
  for (const v of y.out) {
    s.append(svg('line', {x1: PAD.l, x2: W - PAD.r, y1: Y(v), y2: Y(v), class: 'g'}), svg('text', {x: PAD.l - 8, y: Y(v) + 4, 'text-anchor': 'end'}, v.toFixed(y.digits)));
  }
  for (const t of timeTicks(t0, t1, Math.max(2, W / 90))) s.append(svg('text', {x: xOf(t), y: H - 6, 'text-anchor': 'middle'}, clock(t)));
  s.append(svg('path', {d: shown.map((p, i) => `${i ? 'L' : 'M'}${xOf(p.t).toFixed(1)} ${Y(p[k]).toFixed(1)}`).join(''), fill: 'none', stroke: 'var(--c)', 'stroke-width': 2, 'stroke-linejoin': 'round'}));
  let min = Infinity, max = -Infinity; for (const v of values) { min = Math.min(min, v); max = Math.max(max, v); }
  note.textContent = `${min.toFixed(DIGITS[k])} to ${max.toFixed(DIGITS[k])} ${UNIT[k]}`;
  if (hoverT !== null) {
    const p = nearest(hoverT), x = xOf(p.t);
    s.append(svg('line', {x1: x, x2: x, y1: PAD.t, y2: H - PAD.b, class: 'cross'}), svg('circle', {cx: x, cy: Y(p[k]), r: 4.5, fill: 'var(--c)', stroke: 'var(--surface)', 'stroke-width': 2}));
  }
}

function nearest(t) {
  let a = 0, b = shown.length - 1;
  while (b - a > 1) { const m = (a + b) >> 1; if (shown[m].t < t) a = m; else b = m; }
  return t - shown[a].t < shown[b].t - t ? shown[a] : shown[b];
}

let curveDots = [];
function drawCurve() {
  const s = $('curve'), W = s.clientWidth, H = s.clientHeight, L = 58, R = 24, T = 34, B = 44;
  s.replaceChildren(); curveDots = [];
  if (shown.length < 2) return s.append(svg('text', {x: 24, y: 36, class: 'empty'}, 'Run an MPPT test to trace power against voltage.'));
  const pts = shown.slice(-1000);
  const x = ticks(...bounds(pts.map(p => p.v), 0.5), 8), y = ticks(0, Math.max(1, ...pts.map(p => p.w)), 5);
  const X = v => L + (v - x.out[0]) / (x.out.at(-1) - x.out[0]) * (W - L - R), Y = w => H - B - w / y.out.at(-1) * (H - T - B);
  for (const v of y.out) s.append(svg('line', {x1: L, x2: W - R, y1: Y(v), y2: Y(v), class: 'g'}), svg('text', {x: L - 8, y: Y(v) + 4, 'text-anchor': 'end'}, v.toFixed(y.digits)));
  for (const v of x.out) s.append(svg('text', {x: X(v), y: H - B + 18, 'text-anchor': 'middle'}, v.toFixed(x.digits)));
  s.append(svg('text', {x: L, y: 18, class: 'name'}, 'Power, W'), svg('text', {x: W - R, y: H - 8, 'text-anchor': 'end', class: 'name'}, 'Voltage, V'));
  let best = pts[0];
  for (const p of pts) {
    if (p.w > best.w) best = p;
    curveDots.push({p, x: X(p.v), y: Y(p.w)});
    s.append(svg('circle', {cx: X(p.v), cy: Y(p.w), r: 4, fill: 'var(--w)', 'fill-opacity': .45}));
  }
  const bx = X(best.v), by = Y(best.w), left = bx > W / 2;
  s.append(svg('circle', {cx: bx, cy: by, r: 7, fill: 'none', stroke: 'var(--ink)', 'stroke-width': 2}),
    svg('text', {x: bx + (left ? -14 : 14), y: Math.max(by - 10, 16), 'text-anchor': left ? 'end' : 'start', class: 'strong'}, `Peak ${best.w.toFixed(2)} W at ${best.v.toFixed(2)} V, ${best.a.toFixed(3)} A`));
}

function drawTable() {
  $('view-table').querySelector('tbody').replaceChildren(...shown.slice(-300).reverse().map(p => {
    const tr = document.createElement('tr');
    for (const c of [p.t.toFixed(1), p.v.toFixed(2), p.a.toFixed(3), p.w.toFixed(2), p.temp, p.set?.toFixed(2) ?? '–']) tr.insertCell().textContent = c;
    return tr;
  }));
}

function tip(e, p) {
  const el = $('tip'); el.hidden = !p; if (!p) return;
  el.textContent = `${clock(p.t)}\n${p.v.toFixed(2)} V\n${p.a.toFixed(3)} A\n${p.w.toFixed(2)} W` + (p.set != null ? `\nTarget ${p.set.toFixed(2)} A` : '');
  el.style.left = Math.min(e.clientX + 14, innerWidth - el.offsetWidth - 8) + 'px';
  el.style.top = Math.min(e.clientY + 14, innerHeight - el.offsetHeight - 8) + 'px';
}
all('.strip svg').forEach(s => {
  s.onpointermove = e => {
    if (shown.length < 2 || !tOf) return;
    hoverT = tOf(e.clientX - s.getBoundingClientRect().left); tip(e, nearest(hoverT)); draw();
  };
  s.onpointerleave = () => { hoverT = null; tip(null, null); draw(); };
});
$('curve').onpointermove = e => {
  const box = $('curve').getBoundingClientRect(), mx = e.clientX - box.left, my = e.clientY - box.top;
  let best = null, d = 24 ** 2;
  for (const c of curveDots) { const q = (c.x - mx) ** 2 + (c.y - my) ** 2; if (q < d) { d = q; best = c.p; } }
  tip(e, best);
};
$('curve').onpointerleave = () => tip(null, null);
all('[name=view]').forEach(r => r.onchange = () => {
  for (const v of ['time', 'curve', 'table']) $('view-' + v).hidden = v !== picked('view');
  draw();
});
$('range').onchange = draw;
addEventListener('resize', draw);
refresh();
