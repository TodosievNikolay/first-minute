const id = document.currentScript.dataset.run;
const $ = (x) => document.getElementById(x);
let shown = 0;
async function look() {
  try {
    const s = await (await fetch(`/run/${id}/state`)).json();
    if (s.state === 'done') return location.replace(`/runs/${id}/index.html`);
    for (; shown < s.screens; shown++) $('screens').append(Object.assign(new Image(), { src: `/runs/${id}/screens/${shown}.png`, alt: `Screen ${shown + 1} the bot reached` }));
    $('steps').replaceChildren(...s.steps.map((t) => Object.assign(document.createElement('li'), { textContent: t })));
    if (s.state === 'failed') {
      $('title').textContent = "This didn't work";
      $('lead').textContent = s.why;
      return;
    }
    $('lead').textContent = s.state === 'waiting'
      ? (s.ahead ? `Waiting for ${s.ahead} other game${s.ahead > 1 ? 's' : ''}, about ${s.ahead * 3} minutes.` : 'Next in line.')
      : `This takes a few minutes, ten at most. ${s.elapsed} s so far.`;
  } catch {}
  setTimeout(look, 1000);
}
look();
