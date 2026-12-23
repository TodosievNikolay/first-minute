/** Runs in the game's page before its own code during the real-time minute. Only listens. */
function watch() {
  const w = { started: performance.now(), frames: [], keys: {}, popups: [], sounds: 0 };
  const raf = window.requestAnimationFrame.bind(window);
  let last = null;
  const tick = (t) => {
    if (last !== null) w.frames.push([Math.round(t), Math.round((t - last) * 10) / 10]);
    last = t;
    raf(tick);
  };
  raf(tick);
  // A page inside a portal scrolls when the game lets these keys through.
  const scrolls = new Set(['ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight', 'Space', 'PageUp', 'PageDown']);
  addEventListener('keydown', (e) => {
    if (scrolls.has(e.code)) setTimeout(() => (w.keys[e.code] = e.defaultPrevented), 0);
  }, true);
  const open = window.open;
  window.open = function (url) {
    w.popups.push(String(url));
    return null;
  };
  for (const Type of [window.OscillatorNode, window.AudioBufferSourceNode]) {
    if (!Type) continue;
    const start = Type.prototype.start;
    Type.prototype.start = function (...args) {
      w.sounds++;
      return start.apply(this, args);
    };
  }
  const play = HTMLMediaElement.prototype.play;
  HTMLMediaElement.prototype.play = function () {
    w.sounds++;
    return play.call(this);
  };
  Object.defineProperty(window, '__watch', { value: w });
}
