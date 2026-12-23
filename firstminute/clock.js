// The clock from Twelve Frames (MIT, same author): https://github.com/TodosievNikolay/twelve-frames
/** Runs in the game's page before any of its code. Time, timers, CSS animations and randomness
 *  only move when step() is called, so two runs are identical until the input. */
function installClock(seed) {
  const real = {
    raf: window.requestAnimationFrame.bind(window),
    channel: new MessageChannel(),
    setTimeout: window.setTimeout.bind(window),
    now: performance.now.bind(performance),
  };
  const epoch = 1.7e12;
  let now = 1000;
  let nextId = 1;
  let frame = 0;
  let rafs = new Map();
  const timers = new Map();

  window.requestAnimationFrame = (cb) => (rafs.set(nextId, cb), nextId++);
  window.cancelAnimationFrame = (id) => void rafs.delete(id);
  const addTimer = (cb, ms, every, args) => {
    const fn = typeof cb === 'function' ? cb : () => (0, eval)(String(cb));
    const wait = Math.max(every ? 1 : 0, Number(ms) || 0);
    timers.set(nextId, { fn, args, at: now + wait, every: every ? wait : 0 });
    return nextId++;
  };
  window.setTimeout = (cb, ms, ...args) => addTimer(cb, ms, false, args);
  window.setInterval = (cb, ms, ...args) => addTimer(cb, ms, true, args);
  window.clearTimeout = window.clearInterval = (id) => void timers.delete(id);
  window.requestIdleCallback = (cb) => addTimer(() => cb({ didTimeout: false, timeRemaining: () => 8 }), 1, false, []);
  window.cancelIdleCallback = window.clearTimeout;

  Performance.prototype.now = () => now;
  Object.defineProperty(Event.prototype, 'timeStamp', { configurable: true, get: () => now });
  const RealDate = Date;
  window.Date = class Date extends RealDate {
    constructor(...a) {
      if (a.length) super(...a);
      else super(epoch + now);
    }
    static now() {
      return epoch + now;
    }
  };

  let s = seed >>> 0;
  Math.random = () => {
    s = (s + 0x6d2b79f5) >>> 0;
    let t = s;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };

  // Music schedulers read the audio clock, so it has to follow ours or no two runs play the same notes.
  const audioStart = new WeakMap();
  const audioTime = window.BaseAudioContext && Object.getOwnPropertyDescriptor(BaseAudioContext.prototype, 'currentTime').get;
  if (audioTime)
    Object.defineProperty(BaseAudioContext.prototype, 'currentTime', {
      configurable: true,
      get() {
        if (window.OfflineAudioContext && this instanceof OfflineAudioContext) return audioTime.call(this);
        if (!audioStart.has(this)) audioStart.set(this, now);
        return (now - audioStart.get(this)) / 1000;
      },
    });
  /** The moment on the browser's own audio clock that a time on ours stands for. */
  const realAudioTime = (context, when) => audioTime.call(context) + Math.max(0, when - context.currentTime);

  // Sounds can't be seen on a strip, so log every one the game starts.
  const sounds = [];
  const log = (kind, detail) => sounds.push({ frame, kind, ...detail });
  const round = (v) => Math.round(v * 1000) / 1000;
  // A pitch set with setValueAtTime isn't readable from .value yet, so remember it.
  const scheduled = new WeakMap();
  if (window.AudioParam) {
    const setValueAtTime = AudioParam.prototype.setValueAtTime;
    AudioParam.prototype.setValueAtTime = function (value, when) {
      if (!scheduled.has(this)) scheduled.set(this, value);
      return setValueAtTime.call(this, value, when);
    };
  }
  const pitch = (param) => round(scheduled.get(param) ?? param?.value ?? 0);
  const wrapStart = (Type, kind, describe) => {
    if (!Type) return;
    const start = Type.prototype.start;
    Type.prototype.start = function (when = 0, ...rest) {
      log(kind, { delay: round(Math.max(0, when - this.context.currentTime)), ...describe(this) });
      return start.call(this, realAudioTime(this.context, when), ...rest);
    };
    const stop = Type.prototype.stop;
    Type.prototype.stop = function (when = 0) {
      return stop.call(this, realAudioTime(this.context, when));
    };
  };
  wrapStart(window.OscillatorNode, 'oscillator', (n) => ({ type: n.type, freq: pitch(n.frequency) }));
  wrapStart(window.AudioBufferSourceNode, 'buffer', (n) => ({
    seconds: round(n.buffer?.duration ?? 0),
    rate: pitch(n.playbackRate),
    detune: pitch(n.detune),
  }));
  const play = HTMLMediaElement.prototype.play;
  HTMLMediaElement.prototype.play = function () {
    log('media', { src: (this.currentSrc || this.src).split('/').pop(), rate: this.playbackRate });
    return play.call(this);
  };

  // Frames here go by much faster than files load. Hold the clock while something is loading, so a
  // loading screen takes the same number of frames every time.
  let loading = new Set();
  const track = (promise) => {
    const load = {};
    loading.add(load);
    const done = () => loading.delete(load);
    promise.then(done, done);
    return promise;
  };
  const trackCalls = (owner, ...names) => {
    for (const name of names) {
      const original = owner?.[name];
      if (typeof original !== 'function') continue;
      owner[name] = function (...args) {
        const result = original.apply(this, args);
        return result instanceof Promise ? track(result) : result;
      };
    }
  };
  trackCalls(window, 'fetch', 'createImageBitmap');
  trackCalls(window.Response?.prototype, 'arrayBuffer', 'blob', 'json', 'text');
  trackCalls(window.BaseAudioContext?.prototype, 'decodeAudioData');
  trackCalls(window.FontFace?.prototype, 'load');
  // Engines that are compiled (Unity, Godot, GameMaker) read their files in pieces, then compile them.
  trackCalls(window.ReadableStreamDefaultReader?.prototype, 'read');
  trackCalls(window.WebAssembly, 'compile', 'instantiate', 'compileStreaming', 'instantiateStreaming');
  const settled = (target, ...events) => new Promise((resolve) => events.forEach((e) => target.addEventListener(e, resolve, { once: true })));
  const xhrSend = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.send = function (...args) {
    // Not loadend: a loader that reuses one request (Phaser 2) sends the next file before it fires.
    track(settled(this, 'load', 'error', 'abort', 'timeout'));
    return xhrSend.apply(this, args);
  };
  const scriptSrc = Object.getOwnPropertyDescriptor(HTMLScriptElement.prototype, 'src');
  Object.defineProperty(HTMLScriptElement.prototype, 'src', {
    ...scriptSrc,
    set(url) {
      if (url) track(settled(this, 'load', 'error'));
      scriptSrc.set.call(this, url);
    },
  });
  const src = Object.getOwnPropertyDescriptor(HTMLImageElement.prototype, 'src');
  Object.defineProperty(HTMLImageElement.prototype, 'src', {
    ...src,
    set(url) {
      if (url && this.loading !== 'lazy') track(settled(this, 'load', 'error'));
      src.set.call(this, url);
    },
  });
  /** Loads that take longer than this (a long poll, a stream) stop holding the clock. */
  const PATIENCE = 10000;
  const loaded = async () => {
    const until = real.now() + PATIENCE;
    // One finished file often starts the next, so look again after letting the game react.
    while (loading.size && real.now() < until) {
      await new Promise((resolve) => real.setTimeout(resolve, 1));
      await breathe();
    }
    if (loading.size) loading = new Set();
  };

  const guard = (fn, ...args) => {
    try {
      fn(...args);
    } catch (e) {
      reportError(e);
    }
  };

  // CSS animations and transitions run on the browser's own clock; pin them to ours.
  const started = new WeakMap();
  const syncAnimations = () => {
    for (const a of document.getAnimations()) {
      if (!started.has(a)) {
        if (a.playState === 'paused' || a.playState === 'finished') continue;
        started.set(a, now);
        a.pause();
      }
      if (a.playState === 'finished') continue;
      const at = now - started.get(a);
      const end = a.effect?.getComputedTiming().endTime ?? Infinity;
      if (at >= end) guard(() => a.finish());
      else a.currentTime = at;
    }
  };

  // Let promises, fetches and decoders that are already done deliver their results.
  const breathe = () =>
    new Promise((resolve) => {
      real.channel.port1.onmessage = resolve;
      real.channel.port2.postMessage(0);
    });

  const advance = (dt) => {
    const target = now + dt;
    frame++;
    for (let guardCount = 0; guardCount < 5000; guardCount++) {
      let due = null;
      let dueId = 0;
      for (const [id, t] of timers) if (t.at <= target && (!due || t.at < due.at)) [due, dueId] = [t, id];
      if (!due) break;
      now = Math.max(now, due.at);
      if (due.every) due.at += due.every;
      else timers.delete(dueId);
      guard(due.fn, ...due.args);
    }
    now = target;
    const batch = rafs;
    rafs = new Map();
    for (const cb of batch.values()) guard(cb, now);
    syncAnimations();
  };

  const tf = {
    sounds,
    get frame() {
      return frame;
    },
    async step(n = 1) {
      for (let i = 0; i < n; i++) {
        advance(1000 / 60);
        await breathe();
        if (loading.size) await loaded();
      }
    },
    /** Wait for what is loading without letting time pass. */
    loaded,
    /** Wait until the browser has really put the current state on screen. */
    painted: () => new Promise((resolve) => real.raf(() => real.raf(() => resolve()))),
  };
  Object.defineProperty(window, '__tf', { value: tf });
}
