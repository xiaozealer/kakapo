// ---- playback: every audible clip's chosen take, scheduled at its start with its trim and its clip and track levels
const pjCtx = () => PJ.ctx ||= idleSuspend(new (window.AudioContext || window.webkitAudioContext)());
// A running audio context keeps the computer's audio device and a render thread busy even in silence (battery, and no
// App Nap for Kakapo.app). A playing timeline uses currentTime even when all its remaining clips are muted.
function idleSuspend(ctx, after = 10000) {
  let live = 0, timer = 0;
  const idle = () => {
    clearTimeout(timer);
    timer = setTimeout(() => {
      if (live || ctx.state !== "running") return;
      if (PJ.playing) idle();
      else ctx.suspend();
    }, after);
  };
  const make = ctx.createBufferSource.bind(ctx);
  ctx.createBufferSource = () => {
    const src = make(), start = src.start.bind(src);
    src.start = (...a) => {
      const result = start(...a);
      live++; clearTimeout(timer);
      src.addEventListener("ended", () => { if (!--live) idle(); }, {once: true});
      if (ctx.state === "suspended") ctx.resume();  // decoding may have outlasted the idle timer
      return result;
    };
    return src;
  };
  ctx.addEventListener("statechange", () => {
    if (ctx.state === "running" && !live) idle();
    if (ctx.state === "suspended" && (live || PJ.playing)) ctx.resume();  // playback raced a pending suspend
  });
  if (ctx.state === "running") idle();
  return ctx;
}
function pjBuffer(key) {
  return PJ_BUF[key] ||= (async () => {
    const r = await fetch(artUrl(key, "/audio")); if (!r.ok) throw new Error(r.statusText);
    return await pjCtx().decodeAudioData(await r.arrayBuffer());
  })().catch(() => { delete PJ_BUF[key]; return null; });
}
function pjHalt() {
  PJ.gen++; cancelAnimationFrame(PJ.raf);
  PJ.nodes.forEach(n => { try { n.stop(); } catch (e) { /* not started */ } }); PJ.nodes = [];
}
// Match mixdown's equal-power voice placement and stereo balance without summing the two sides.
function pjOutput(ctx, node, channels, pan) {
  if (!pan) { node.connect(ctx.destination); return; }
  const merge = ctx.createChannelMerger(2), sides = [];
  const input = channels === 1 ? node : node.connect(ctx.createChannelSplitter(2));
  for (const i of [0, 1]) {
    const side = ctx.createGain();
    side.gain.value = Math.sqrt(i ? 1 + pan : 1 - pan);
    sides.push(side.gain);
    input.connect(side, channels === 1 ? 0 : i);
    side.connect(merge, 0, i);
  }
  merge.connect(ctx.destination);
  return sides;  // a chapter can centre the same playing voice for a dry comparison
}
// Temporary clip monitoring uses the chosen, trimmed timeline audio, never a saved solo.
function pjListen(c) {
  if (!pjCanEditAudio(c)) return;
  if (PJ.listen === c.id) return pjPause();
  if (!pjShown()) {
    if (PLAYALL) stopPlayAll(); else if (abLive()) PLAYER.pause();
    abMusicStop();
  }
  PJ.listen = c.id;
  pjRefreshTimeline(); pjClipBar();
  pjPlay(pjShown() ? PJ.t : AB.t);
}
async function pjPlay(from = PJ.t) {
  pjHalt(); pjAuditionStop();
  const preview = pjClip(PJ.listen);
  const total = preview ? pjStart(preview) + pjDur(preview) : pjTotal();
  if (!total) return;
  if (preview) {
    if (from < pjStart(preview) || from >= total - 0.05) from = pjStart(preview);
  } else if (from >= total - 0.05) from = 0;
  const ctx = pjCtx(), gen = ++PJ.gen;
  if (ctx.state === "suspended") await ctx.resume();
  if (gen !== PJ.gen) return;
  PJ.playing = true; PJ.t = from; pjShowPlay();
  const at = await pjSchedule(from, gen);
  if (at == null) return;
  if (preview && !PJ.nodes.length) { pjPause(); toast(t("Playback failed.")); return; }
  PJ.t0 = from; PJ.at = at; pjVideo(true);
  const tick = () => {
    if (gen !== PJ.gen) return;
    PJ.t = PJ.t0 + Math.max(0, ctx.currentTime - PJ.at);
    if (PJ.t >= total) { PJ.t = total; if (preview && abPj()) { AB.t = total; abHead(); } return pjPause(); }
    if (preview && abPj()) { AB.t = PJ.t; abHead(true); }
    else { pjHead(true); pjVideoSync(); }
    PJ.raf = requestAnimationFrame(tick);
  };
  tick();
}
async function pjSchedule(from, gen, clock) {  // every audible clip from `from`; the time they start on (null: stopped meanwhile). clock(at): the timeline's time at an audio clock time, when something else keeps it (a chapter's narration)
  const ctx = pjCtx(), T = pjTracks(), solo = T.some(x => x.solo);
  const audition = clock && AB.monitor?.track;  // chapter only: audition even a muted layer without unmuting it in the mix
  const level = clock && !audition && chapterStereo(AB.lay) ? Math.SQRT1_2 : 1;
  const audible = Object.values(pjClips()).filter(c => {
    const tr = pjTrackOf(c);
    if (!tr || !pjTake(c) || pjStart(c) + pjDur(c) <= from) return false;
    if (!clock && PJ.listen) return c.id === PJ.listen;
    return !c.mute && (audition ? tr.id === audition : !tr.mute && (!solo || tr.solo));
  });
  const bufs = await Promise.all(audible.map(c => pjBuffer(pjTake(c))));
  if (gen !== PJ.gen) return null;
  const at = ctx.currentTime + 0.05;
  if (clock) from = clock(at);
  audible.forEach((c, k) => {
    const b = bufs[k]; if (!b) return;
    const s = pjStart(c), into = Math.max(0, from - s), trim = pjTrim(c), len = Math.min(pjDur(c) - into, b.duration - trim - into);
    if (len <= 0) return;
    const src = ctx.createBufferSource(), g = ctx.createGain(), v = level * dbGain((+c.gain_db || 0) + (+pjTrackOf(c).gain_db || 0));
    const t0 = at + Math.max(0, s - from), t1 = t0 + len, fade = Math.min(+(c.trim && c.trim.fade_out_s) || 0, pjDur(c));
    src.buffer = b; g.gain.value = v;
    if (fade > 0) {  // its last seconds fade to silence (trim.fade_out_s), as the mixdown does (linear here, near enough)
      const f0 = t1 - fade; g.gain.setValueAtTime(f0 > t0 ? v : v * (t1 - t0) / fade, Math.max(t0, f0)); g.gain.linearRampToValueAtTime(0, t1);
    }
    // Keep the live drag adjustment independent of scheduled fade automation.
    src.clipId = c.id; src.adjust = ctx.createGain();
    src.connect(src.adjust); src.adjust.connect(g);
    pjOutput(ctx, g, b.numberOfChannels, PJ.p?.channels === 2 ? c.pan : 0);
    src.start(t0, trim + into, len);
    PJ.nodes.push(src);
  });
  return at;
}
function pjPause(keepPreview = false) {
  pjHalt(); PJ.playing = false; pjVideo(false); pjShowPlay();
  if (PJ.listen && keepPreview !== true) { PJ.listen = null; pjRefreshTimeline(); pjClipBar(); }
}
const pjToggle = () => PJ.playing ? pjPause() : pjPlay(PJ.t);
function pjSeek(x) { PJ.t = Math.max(0, Math.min(x, pjTotal())); if (PJ.playing) pjPlay(PJ.t); else { pjHead(); pjVideo(false); } }
function pjShowPlay(force) {
  const b = $("pjplay"), st = PJ.playing ? "pause" : "play";
  if (force || b.dataset.state !== st) { b.dataset.state = st; setTool(b, PJ.playing ? t("Pause") : t("Play"), st); }
  pjHead();
}
function pjHead(follow) {
  pjHeadAt($("pjtl"), "pjhead", "pjknob", PJ.t * PJ.pps, follow);
  $("pjtime").textContent = `${evClock(PJ.t)} / ${evClock(pjTotal())}`;
  document.querySelectorAll("#pjtl .pj-cap").forEach(cap => {  // the sentence being heard is marked on its clip
    const c = pjClip(cap.parentElement.dataset.cid); if (!c) return;
    const at = PJ.t - pjStart(c) + pjTrim(c);
    cap.querySelectorAll("span").forEach(s => s.classList.toggle("on", at >= +s.dataset.s && at < +s.dataset.e));
  });
}
function pjAudition(key) {  // one take alone, from the inspector
  PJ.audio ||= Object.assign(new Audio(), {onended: () => { PJ.aud = null; renderInspector(); }});
  if (PJ.aud === key) pjAuditionStop();
  else { pjPause(); PJ.audio.src = artUrl(key, "/audio"); PJ.audio.play().catch(() => {}); PJ.aud = key; }
  renderInspector();
}
function pjAuditionStop() { if (PJ.audio && PJ.aud) { PJ.audio.pause(); PJ.aud = null; } }
