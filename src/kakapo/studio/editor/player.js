// ---- playback: one player; a row shows a pause button while its line plays
// ---- the line player: lines, samples and clips play on the Projects timeline's audio clock (pjCtx), as decoded files.
// A chapter's narration and its Music and Sounds then keep one time, a line starts on the sample Play All's pause ends
// on, and a line plays at the level its export gives it (gainDb, up to the export's peak ceiling). Never through a
// MediaElementAudioSourceNode: in Kakapo.app that cut the start of every line (2026-12-01). It answers as an audio
// element does (paused, ended, currentTime, duration, src, play(), pause(), the same events), so its readers are the same.
const PEAK_MAX = 10 ** (-3 / 20);  // the export's true-peak ceiling (TP=-3): a line turned up stops there
const LINE_BUF = new Map();  // url -> Promise<AudioBuffer | null>: the files the line player has decoded, the last few kept
function lineBuffer(url) {
  let b = LINE_BUF.get(url);
  if (b) { LINE_BUF.delete(url); LINE_BUF.set(url, b); return b; }
  b = (async () => {
    const r = await fetch(url); if (!r.ok) throw new Error(r.statusText);
    const a = await pjCtx().decodeAudioData(await r.arrayBuffer());
    let peak = 0;
    for (let c = 0; c < a.numberOfChannels; c++) { const x = a.getChannelData(c); for (let k = 0; k < x.length; k++) { const v = Math.abs(x[k]); if (v > peak) peak = v; } }
    return Object.assign(a, {peak});
  })().catch(() => { LINE_BUF.delete(url); return null; });
  LINE_BUF.set(url, b);
  while (LINE_BUF.size > 12) LINE_BUF.delete(LINE_BUF.keys().next().value);  // a few lines ahead and behind: a chapter is never held whole
  return b;
}
class LinePlayer extends EventTarget {
  constructor() { super(); Object.assign(this, {dataset: {}, url: "", buf: null, node: null, t0: 0, off: 0, run: false, end: false, gen: 0, gainDb: 0, tick: 0}); }
  get src() { return this.url; }
  set src(u) {
    u = u || ""; if (u === this.url) return;
    this.halt(); Object.assign(this, {url: u, buf: null, off: 0, end: false}); this.gen++;
    this.emit("emptied"); if (u) lineBuffer(u);  // decoding starts now
  }
  load() { if (this.url) lineBuffer(this.url); }
  get paused() { return !this.run; }
  get ended() { return this.end; }
  get duration() { return this.buf ? this.buf.duration : NaN; }
  get position() { return this.positionAt(pjCtx().currentTime); }
  positionAt(at) { return this.run || this.end ? at - this.t0 : this.off; }  // seconds into the file at an audio clock time: below 0 before a start it waits for, past the end after it
  get currentTime() { return Math.max(0, Math.min(this.position, this.buf ? this.buf.duration : Infinity)); }
  set currentTime(v) { const run = this.run; this.halt(); this.off = Math.max(0, +v || 0); this.end = false; if (run) this.play().catch(() => {}); }
  get endsAt() { return this.t0 + this.duration; }  // when the file ends, or ended, on the audio clock
  wake() { const c = pjCtx(); if (c.state === "suspended") c.resume(); }  // in the click or key that asked, before anything is awaited
  async play(when) {  // when: the audio clock's time to start at (the end of Play All's pause); at once when it has passed
    const gen = ++this.gen, url = this.url; this.wake();
    if (!url) throw new DOMException("Nothing to play", "NotSupportedError");
    const buf = this.buf || await lineBuffer(url);
    if (gen !== this.gen || url !== this.url) throw new DOMException("Another play or pause came first", "AbortError");
    if (!buf) throw new DOMException("The file could not be read", "NotSupportedError");
    this.buf = buf; this.halt();
    if (this.end || this.off >= buf.duration) this.off = 0;
    const ctx = pjCtx(), src = ctx.createBufferSource(), amp = ctx.createGain(), g = 10 ** ((+this.gainDb || 0) / 20);
    amp.gain.value = g > 1 && buf.peak ? Math.min(g, Math.max(1, PEAK_MAX / buf.peak)) : g;
    this.amp = amp; this.level = amp.gain.value;
    if (this.pan != null) amp.gain.value *= Math.SQRT1_2;  // same total power across two channels
    src.buffer = buf; src.connect(amp);
    this.sides = pjOutput(ctx, amp, buf.numberOfChannels, this.pan);
    const at = Math.max(ctx.currentTime + 0.02, +when || 0);
    src.start(at, this.off); Object.assign(this, {node: src, t0: at - this.off, run: true, end: false});
    src.onended = () => {
      if (this.node !== src) return;  // stopped: pause() or another file
      Object.assign(this, {node: null, run: false, end: true, off: buf.duration}); clearInterval(this.tick);
      this.emit("timeupdate"); this.emit("pause"); this.emit("ended");  // as an audio element ends
    };
    this.emit("play");
    clearInterval(this.tick); this.tick = setInterval(() => this.emit("timeupdate"), 250);
  }
  monitor(target) {  // smooth the comparison without seeking the line or changing its saved gain
    if (!this.node) return;
    const now = pjCtx().currentTime, pan = target?.narration ? 0 : this.pan;
    const fade = (gain, to) => {
      const value = gain.value;
      gain.cancelScheduledValues(now);
      gain.setValueAtTime(value, now);
      gain.linearRampToValueAtTime(to, now + 0.008);
    };
    const level = !target && this.pan != null ? this.level * Math.SQRT1_2 : this.level;
    fade(this.amp.gain, target?.track ? 0 : level);
    this.sides?.forEach((gain, i) => fade(gain, Math.sqrt(i ? 1 + pan : 1 - pan)));
  }
  pause() { this.gen++; if (!this.run) return; this.off = this.currentTime; this.halt(); this.emit("pause"); }
  halt() { const n = this.node; Object.assign(this, {node: null, run: false}); clearInterval(this.tick); if (n) try { n.stop(); } catch (e) { /* not started */ } }
  emit(type) { const e = new Event(type); this.dispatchEvent(e); if (typeof this["on" + type] === "function") this["on" + type](e); }
}
const PLAYER = new LinePlayer();
// the level a line plays at: the export's (gain_db + level_db, chapter_strip.layout), read from the strip's layout of
// these lines, or asked for the levels alone when the strip is closed. A layout not back in time: the last one, whose
// levels are those of the files it had (a line made since: the chapter's level only).
const LV = {sig: "", lay: null, ask: null, last: null};
function lineLevels(wait = 1000) {
  if (AB.none) return Promise.resolve(null);
  const a = abAsk();
  if (AB.lay && AB.sig === a.sig) return Promise.resolve(LV.last = AB.lay);
  if (LV.sig !== a.sig) { LV.sig = a.sig; LV.lay = null; LV.ask = abFetch(a).then(r => { if (LV.sig === a.sig) LV.lay = LV.last = r; return r; }, () => null); }
  if (LV.lay) return Promise.resolve(LV.lay);
  return Promise.race([LV.ask, new Promise(res => setTimeout(() => res(null), wait))]).then(r => r || LV.last);
}
function lineDb(lay, i) {  // the layout's level_db + gain_db of line i's audio, found by its file
  if (!lay) return 0;
  const path = lines()[i] && lines()[i].res && lines()[i].res.path, L = lay.lines || [];
  const x = path ? (L[i] && L[i].path === path ? L[i] : L.find(y => y.path === path)) : null;
  return (+lay.level_db || 0) + (x ? +x.gain_db || 0 : 0);
}
function chapterStereo(lay) {
  return !!lay?.lines?.some(x => Number.isFinite(x.pan) && x.pan !== 0 && Math.abs(x.pan) <= 1);
}
function linePan(lay, i) {
  const row = lay?.lines?.[i];
  // null = ordinary narration. An unplaced line in a stereo mix gets the same
  // two-channel level adjustment as its neighbours, with the voice centred.
  if (!row?.path || row.path !== lines()[i]?.res?.path || !chapterStereo(lay)) return null;
  return Number.isFinite(row.pan) && Math.abs(row.pan) <= 1 ? row.pan : 0;
}
function playUrl(url, i, at, how = {}) {  // a second press on the button of what plays pauses it; a third goes on from there. at: seconds in to start from (the strip's playhead); how: {when (Play All: the audio clock's time the pause ends), db (a line's level)}
  const p = PLAYER;
  p.pan = how.pan ?? null;
  if (at == null && how.when == null && p.dataset.url === url && p.src && !p.ended && (i ?? null) === PLAY_I) { if (!p.paused) return p.pause(); if (p.currentTime > 0) return p.play(); }
  PLAY_I = i ?? null; p.dataset.url = url;
  p.src = url;  // decoded already when Play All asked for it during the line before (lineBuffer)
  p.gainDb = how.db || 0;
  if (at != null) p.currentTime = at;  // where it starts
  const r = p.play(how.when); markPlaying();
  r.catch(err => { if (err.name !== "AbortError") { toast(t("This recording could not be played: its file is missing or unreadable"), 5000); markPlaying(); } });
  return r;
}
function markSources() {  // the play buttons of samples, clips and recordings: Pause while theirs plays
  studioUI.refresh("audio");
  const p = PLAYER, on = !p.paused && !p.ended ? p.dataset.url : null;
  document.querySelectorAll("[data-src]").forEach(b => {
    const u = b.querySelector("use"), tx = [...b.childNodes].find(n => n.nodeType === 3 && n.textContent.trim()), me = b.dataset.src === on;
    if (u) { b.dataset.ic ??= u.getAttribute("href"); u.setAttribute("href", me ? "#i-pause" : b.dataset.ic); }
    if (tx) { b.dataset.lbl ??= tx.textContent; tx.textContent = me ? t("Pause") : b.dataset.lbl; }
    if (b.hasAttribute("aria-label")) { b.dataset.al ??= b.getAttribute("aria-label"); b.setAttribute("aria-label", me ? t("Pause") : b.dataset.al); }
    b.classList.toggle("on", me);
  });
}
function markPlaying() {
  lines().forEach((l, i) => updateRow(i));
  renderInspector();
  setTool($("playall"), ...playAllLabel());
  markSources(); abPlayState();
}
["play", "pause", "ended", "emptied"].forEach(ev => PLAYER.addEventListener(ev, markPlaying));
function nowPlaying() {  // the line playing, its voice and time, in the activity view (unless a batch job reports there)
  const p = PLAYER, l = PLAY_I == null ? null : lines()[PLAY_I], on = !p.paused && l;
  if (BUSY || lines().some(x => x.busy)) return;
  $("progtxt").textContent = on ? `${t("Line {n}", {n: PLAY_I + 1})} · ${voiceName(l.voice)} · ${clock(p.currentTime)} / ${clock(p.duration || 0)}` : "";
  $("prog").style.display = on ? "block" : "none";
  $("prog").firstElementChild.style.width = on && p.duration ? (100 * p.currentTime / p.duration) + "%" : 0;
}
["timeupdate", "play", "pause", "ended", "emptied"].forEach(ev => PLAYER.addEventListener(ev, nowPlaying));
async function play(i, at) {
  if (at == null && isPlaying(i)) return PLAYER.pause();
  const line = lines()[i]; if (!line || !abChapterShown()) return;
  // Start the player's request before generation. A later pause, project
  // switch or audition must also win while waiting for the line's levels.
  const request = ++PLAYER.gen;
  PLAYER.wake(); const r = await gen(i);
  const current = () => PLAYER.gen === request && abChapterShown() && lines()[i] === line && line.res === r;
  if (!r || !current()) return;
  const layout = await lineLevels();
  if (current()) playUrl(r.url, i, at, {db: lineDb(layout, i), ...(at != null ? {pan: linePan(layout, i)} : {})});
}
