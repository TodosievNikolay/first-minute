const s = JSON.parse(document.getElementById('data').textContent);
const $ = (id) => document.getElementById(id);
const total = s.seconds || s.pictures.at(-1) || 1;
const clock = (t) => `${Math.floor(t / 60)}:${String(Math.floor(t % 60)).padStart(2, '0')}`;
const pc = (t) => `${(Math.min(t, total) / total) * 100}%`;
const inputs = s.moments.filter((m) => m.kind === 'input');
const lane = (m) => (m.text.startsWith('click') ? 'click' : m.text);

// ---- the timeline
const grid = $('lanes');
let rows = 0;
const place = (el, column) => { el.style.gridRow = rows; el.style.gridColumn = column; grid.append(el); };
const row = (label, cls = '') => {
  rows++;
  const name = Object.assign(document.createElement('div'), { className: 'label', textContent: label });
  const track = Object.assign(document.createElement('div'), { className: `track ${cls}` });
  place(name, 1);
  place(track, 2);
  return track;
};
const bar = (track, from, to, cls = '') => {
  const i = document.createElement('i');
  i.className = cls;
  i.style.left = pc(from);
  i.style.width = pc(Math.max(0, to - from));
  track.append(i);
  return i;
};
const events = row('what happened', 'events');
const say = (at, text) => {
  const b = document.createElement('b');
  b.textContent = text;
  b.style.left = pc(at);
  events.append(b);
};
if (s.playing_at) { bar(events, 0, s.playing_at, 'way'); say(0, 'getting in'); }
for (const m of s.moments) {
  if (m.kind === 'out') { bar(events, m.at, m.until ?? total); say(m.at, 'out of the game'); }
  if (m.kind === 'stuck') { bar(events, m.at, m.until ?? total, 'stop'); say(m.at, 'stuck'); }
  if (m.kind === 'crash') { bar(events, m.at, total, 'stop'); say(m.at, 'crashed'); }
}
for (const name of new Set(inputs.map(lane))) {
  const track = row(name);
  for (const m of inputs) if (lane(m) === name) bar(track, m.at, m.until ?? m.at);
}
const STEP = 0.25;
const slowest = [];
for (const [t, ms] of s.frames) if (t >= 0) slowest[Math.floor(t / STEP)] = Math.max(slowest[Math.floor(t / STEP)] ?? 0, ms);
if (slowest.length) {
  const track = row('slowest frame', 'pace');
  const top = Math.max(50, ...slowest.filter(Boolean));
  slowest.forEach((ms, i) => { if (ms) bar(track, i * STEP, (i + 0.8) * STEP, ms > 50 ? 'slow' : '').style.height = `${(ms / top) * 100}%`; });
}
rows++;
const ticks = Object.assign(document.createElement('div'), { className: 'ticks' });
for (let t = 0; t <= total; t += total > 40 ? 10 : 5) {
  const mark = Object.assign(document.createElement('span'), { textContent: clock(t) });
  mark.style.left = pc(t);
  ticks.append(mark);
}
place(ticks, 2);
const over = Object.assign(document.createElement('input'), { type: 'range', className: 'over', min: 0, max: total, step: 0.05, value: 0 });
over.setAttribute('aria-label', 'Position in the replay');
over.style.gridRow = `1 / ${rows}`;
grid.append(over);

// ---- the replay
const pictures = s.pictures.map((_, i) => {
  const img = new Image();
  img.src = `replay/${String(i).padStart(4, '0')}.jpg`;
  return img;
});
let now = 0;
let playing = null;
function show(t) {
  now = Math.max(0, Math.min(total, t));
  let i = s.pictures.findLastIndex((at) => at <= now);
  if (i < 0) i = 0;
  if (pictures[i]) $('frame').src = pictures[i].src;
  over.value = now;
  over.setAttribute('aria-valuetext', clock(now));
  const held = inputs.filter((m) => m.at <= now + 0.05 && (m.until ?? m.at) + 0.1 >= now);
  $('time').textContent = clock(now);
  $('held').replaceChildren(...held.map((m) => Object.assign(document.createElement('kbd'), { textContent: lane(m) })));
  const click = held.findLast((m) => lane(m) === 'click');
  const at = click?.text.match(/(\d+)%, (\d+)%/);
  $('touch').hidden = !at;
  if (at) { $('touch').style.left = `${at[1]}%`; $('touch').style.top = `${at[2]}%`; }
}
function stop() { cancelAnimationFrame(playing); playing = null; $('play').textContent = 'Play'; }
function play() {
  if (now >= total - 0.1) now = 0;
  let last = performance.now();
  const tick = (t) => {
    show(now + (t - last) / 1000);
    last = t;
    if (now >= total) stop(); else playing = requestAnimationFrame(tick);
  };
  playing = requestAnimationFrame(tick);
  $('play').textContent = 'Pause';
}
$('play').onclick = () => (playing ? stop() : play());
over.oninput = () => { stop(); show(Number(over.value)); };
for (const b of document.querySelectorAll('.go')) b.onclick = () => { stop(); show(Math.max(0, Number(b.dataset.at) - 1.5)); play(); };
show(s.playing_at ?? 0);
