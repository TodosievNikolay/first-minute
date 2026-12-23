/** For computers without a graphics card, where every picture is computed on the processor. The bot lets hundreds
 *  of frames pass and looks at a few. The others needn't be drawn: the game still computes them, but what it
 *  draws to the screen with WebGL is left out. Runs in the game's page after clock.js. */
(() => {
  /** Frames drawn before each look. Two, for effects that mix in the frame before. */
  const SEEN = 2;
  /** Only games that draw all the time. One that draws when something has changed would lose that picture for good. */
  const STEADY = 30;

  let unseen = false;
  const screens = new Map(); // what is known about each context
  const about = (gl) => {
    if (!screens.has(gl)) screens.set(gl, { onTop: gl.getContextAttributes()?.preserveDrawingBuffer, drew: false, steady: 0, own: null });
    return screens.get(gl);
  };

  const step = window.__tf.step;
  window.__tf.step = async (n = 1) => {
    for (let left = n; left > 0; left--) {
      unseen = left > SEEN;
      await step(1);
      for (const s of screens.values()) {
        s.steady = s.drew ? s.steady + 1 : 0;
        s.drew = false;
      }
    }
    unseen = false;
  };

  for (const Type of [window.WebGLRenderingContext, window.WebGL2RenderingContext]) {
    if (!Type) continue;
    // Pictures a game draws for itself (shadows, textures) are always made: it may do that only once.
    const bind = Type.prototype.bindFramebuffer;
    Type.prototype.bindFramebuffer = function (target, buffer) {
      if (target !== 0x8ca8) about(this).own = buffer; // READ_FRAMEBUFFER is not drawn to
      return bind.call(this, target, buffer);
    };
    for (const name of ['drawArrays', 'drawElements', 'drawArraysInstanced', 'drawElementsInstanced', 'drawRangeElements']) {
      const draw = Type.prototype[name];
      if (!draw) continue;
      Type.prototype[name] = function (...args) {
        const s = about(this);
        if (!s.own) {
          s.drew = true;
          if (unseen && !s.onTop && s.steady >= STEADY) return;
        }
        return draw.apply(this, args);
      };
    }
  }
})();
