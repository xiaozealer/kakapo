// ---- the chapter's timeline strip, under its lines and the inspector (studio/chapter_strip.py). The narration is one
// read-only track drawn from the chapter's lines each time they change: every line where the export puts it, in its
// speaker's colour, one without audio dashed at its estimated length. A book's chapter also has its own Music and Sounds
// tracks: an ordinary project linked to the chapter, made the first time something is added, which the Projects view's
// drawing, clip operations, plans and inspector work on unchanged. While the chapter is shown, PJ holds that project (the
// Projects view is never shown at the same time; opening it puts its own project back).
const AB_KIND = {"add-music": "music", "add-effect": "effects"};  // the kind of track each one's result goes on (abAdds adds the plugins' own)
const AB_ADD = ["add-music", "add-effect"];  // the Add tasks offered here: music and sounds (the narration is the chapter's own)
const AB_MAKES = {"music/1": "music", "sfx/1": "effects"};  // a plugin's Add task is offered here too when its last step makes one of these
function abChapterShown() { return !document.body.matches(".exportsmode, .projmode"); }
// the chapter the studio keeps for the lines on screen: a book's, or a chapter of your own (OWNCH); the sample chapter has none
function abBook() { return MODE === "book" && BOOKCH ? BOOKCH : MODE === "own" && OWNCH ? OWNCH : null; }
function abKeyNow() { const ch = abBook(); return ch ? `book:${ch.book.id}:${ch.chapter.n}` : MODE; }
const abUrl = (ch, rest = "") => `/api/books/${encodeURIComponent(ch.book.id)}/chapters/${ch.chapter.n}${rest}`;
// Folding the timeline hides its editing surfaces. Full chapter playback still
// needs the backing project and the same line clock as the expanded timeline.
function abMixReady() { return !!(AB.pid && abBook() && abChapterShown() && PJ.id === AB.pid && PJ.p && !pjAll()); }
function abPj() { return AB.open && abMixReady(); }
function abClipSel() { return abPj() && !!PJ.sel && !!pjClip(PJ.sel); }
function abLines() { return (AB.lay && AB.lay.lines) || []; }
function abTotal() { return Math.max(+(AB.lay && AB.lay.duration_s) || 0, abPj() ? pjTotal() : 0); }
const abKindName = k => k === "effects" ? t("Sounds") : pjKind(k);  // the strip's names: its sound effects are Sounds
function abToggle(open = !AB.open) {
  AB.open = open; pref("strip", open ? "1" : "0");
  if (!open && PJ.listen) pjPause();
  if (!open && PJ.sel && PJ.id === AB.pid && !pjShown()) { PJ.sel = null; renderInspector(); }
  abRender();
  if (open) { abLoad(true); requestAnimationFrame(() => abLineSelected()); }
}
function abChanged(force) {  // the chapter's lines changed: the layout is read again a moment later (once for a burst of changes)
  clearTimeout(AB.timer);
  // A first saved recording reveals the strip unless the user closed it.
  if (!AB.open && !AB.none && pref("strip") === null && lines().some(l => l.res?.path)) {
    AB.open = true;
    abRender();
  }
  const key = abKeyNow();
  if (key !== AB.key) {
    if (AB.key) { stopPlayAll(); PLAYER.pause(); PLAY_I = null; }
    AB.gen++; AB.key = key; AB.selected = null; AB.cue = null; AB.lay = null; AB.pid = null; AB.err = null; AB.sig = ""; AB.t = 0;
    abMusicStop(); force = true; abRender();
  }
  if (AB.none) return;
  AB.timer = setTimeout(() => AB.open || abBook() ? abLoad(force) : lineLevels(), force ? 30 : 700);
}
function abAsk() {  // what the layout of the lines on screen is asked with: {ch (a book's chapter), sent (Your own chapter's lines), sig}
  const ch = abBook(), L = lines();
  const sent = ch ? null : L.map(l => ({text: l.text, voice: l.voice, label: l.label, volume: l.volume || 0, gain: l.gain || 0, speed: l.speed || 1, res: l.res && l.res.path ? {path: l.res.path} : null}));
  return {ch, sent, sig: ch ? abUrl(ch) + JSON.stringify(L.map(l => [l.text, l.voice, l.res && l.res.path])) : MODE + JSON.stringify(sent)};
}
async function abFetch(a) {
  if (!a.ch) return a.sent.length ? pjApi("POST", "/api/own/timeline", {lines: a.sent}) : {lines: [], duration_s: 0};
  if (!(await flushChapter(a.ch))) throw new Error(t("Could not save the chapter: {err}", {err: t("Try Again")}));
  const read = pjApi("GET", abUrl(a.ch, "/timeline"));
  AB.reading = {ch: a.ch, sig: a.sig, read};
  try { return await read; }
  finally { if (AB.reading?.read === read) AB.reading = null; }
}
// The first layout writes the export gaps and gains. Taking the scene revision
// before it settles can invalidate a picker that the editor just opened.
async function abSceneReady() {
  const a = abAsk();
  if (!a.ch || !abChapterShown()) return false;
  if (AB.reading?.ch === a.ch && AB.reading.sig === a.sig) await AB.reading.read;
  else if (!(AB.lay && AB.sig === a.sig) && !(LV.lay && LV.sig === a.sig)) await abFetch(a);
  return abBook() === a.ch && abChapterShown() && abAsk().sig === a.sig;
}
// A chapter can gain or lose backing clips without any change in the script
// signature. Refresh both the strip and the visible tracks on apply and undo.
async function abReloadSaved() {
  clearTimeout(AB.timer);
  await abLoad(true, true);
}
async function abLoad(force, reloadTracks = false) {
  if ((!AB.open && !abBook()) || AB.none || !abChapterShown()) return abRender();
  const a = abAsk(), sig = a.sig;
  const same = !force && sig === AB.sig && AB.lay;
  if (!same) {
    const gen = ++AB.gen;
    try {
      const r = await abFetch(a);
      if (gen !== AB.gen || !abChapterShown() || a.ch !== abBook()) return;
      AB.sig = sig; AB.lay = r; AB.err = null; AB.pid = (r.extras && r.extras.project) || null;
    } catch (e) {
      if (gen !== AB.gen || !abChapterShown() || a.ch !== abBook()) return;
      if ((e.status === 404 && e.raw === "Not Found") || e.status === 405) { AB.none = true; return abRender(); }  // a server without the strip
      AB.err = e.message; AB.lay = null; AB.sig = "";
    }
  }
  // read as the strip is shown it: without the lines (pjAll: as the Projects view read it)
  if (AB.pid && PJ.list != null && !pjShown() && (reloadTracks || PJ.id !== AB.pid || !PJ.p || pjAll())) { abUse(AB.pid); await pjLoad(); if (!abPj()) abRender(); return; }
  if (!same) abRender();
}
function abUse(pid) {  // the chapter's project of Music and Sounds goes into PJ
  if (pjShown() || PJ.id === pid) return;
  pjPause(); abMusicStop();
  Object.assign(PJ, {id: pid, p: null, err: null, sel: null, t: 0, zoom: 1, busy: "", importErr: null});
}
function abRender() {
  if (AB.monitor && (!AB.open || !abHasMix(AB.monitor.track))) abMonitor(null, false);
  studioUI.views.syncStrip?.();
  const box = $("abbody");
  $("abstrip").classList.toggle("none", AB.none);
  $("abbtn").setAttribute("aria-expanded", AB.open); box.hidden = !AB.open; $("abtools").hidden = !AB.open;
  $("abadd").hidden = !abBook() || PJ.list == null;
  abTodoRender(); abTargetRender(); abTime();
  if (!pjShown()) pjClipBar();
  if (!AB.open || PJ.drag) return;
  abFollow(); abSelectionTime(SEL[MODE]);
  if (box.contains(document.activeElement) && document.activeElement.matches(".pj-tname")) return;  // a track's name being typed
  studioUI.views.timeline(box, true);
  $("abzout").disabled = $("abfit").disabled = AB.zoom <= 1;
  abHead();
}
function abTime() {
  $("abtime").textContent = `${evClock(AB.t)} / ${AB.lay && AB.lay.estimated ? "≈" : ""}${evClock(abTotal())}`;
}
function abHead(follow) { pjHeadAt($("abbody"), "abhead", "abknob", AB.t * AB.pps, follow && AB.open); abTime(); }  // following: the strip keeps the playhead in view
const abZoom = f => pjZoomOf($("abbody"), AB, f ? AB.zoom * f : 1, abRender);  // f: a factor, or 0 to fit the whole chapter
// ---- selection both ways: a line selected marks its clip (and the strip scrolls to it); a clip clicked selects its line
function abSelectionTime(i) {
  if (AB.selected !== i && abLines()[i]) {
    AB.selected = i;
    if (AB.cue && AB.cue.i !== i) AB.cue = null;
    if (!abLive() && !AB.cue) { AB.t = abLines()[i].start_s; abHead(); }
  }
}
function abLineSelected() {
  if (abClipSel()) { PJ.sel = null; pjMarkSel(); }
  if (!AB.open) return;
  const i = SEL[MODE], box = $("abbody");
  abSelectionTime(i);
  box.querySelectorAll(".ab-ln").forEach(el => { const on = +el.dataset.line === i; el.classList.toggle("on", on); el.setAttribute("aria-pressed", on); el.tabIndex = on ? 0 : -1; });
  const el = box.querySelector(`.ab-ln[data-line="${i}"]`); if (!el) return;
  const x = el.offsetLeft, w = el.offsetWidth, view = box.clientWidth - PJ_HEAD;
  if (x < box.scrollLeft || x + Math.min(w, view / 2) > box.scrollLeft + view) box.scrollLeft = Math.max(0, x - 40);
}
function abPointer(e) {
  if (e.button !== 0 || e.ctrlKey) return;  // a control-click is a right click on a Mac
  const inner = e.target.closest(".pj-inner"); if (!inner || e.target.closest(".pj-th, button, input")) return;
  const ln = e.target.closest(".ab-ln");
  if (!pjOnHead(e, inner)) {
    if (ln && abLines()[+ln.dataset.line]?.estimated) {
      e.preventDefault(); AB.cue = null;
      select(+ln.dataset.line, true); return;
    }
    if (e.target.closest(".pj-clip[data-cid]") && abPj()) return pjPointer(e);
  }
  if (abClipSel()) pjSelect(null);
  const was = abLive(); if (was) { if (PLAYALL) stopPlayAll(); else PLAYER.pause(); }
  pjScrub(e, inner, time => { AB.t = Math.min(abTotal(), time); abHead(); }, (released, dragged) => {
    if (!abLines().length || !lines().length) return;
    if (released && was) return abPlayAt(AB.t);
    const {i, at} = abLineAt(AB.t);
    AB.cue = {i, at};
    select(i, true, ln && released && !dragged ? "selection" : "playhead");
  });
}
function abSeekClip(time) {
  AB.t = Math.min(abTotal(), time);
  abHead();
  if (!abLines().length || !lines().length) return;
  if (abLive()) {
    if (!PLAYALL) PLAYER.pause();
    return abPlayAt(AB.t);
  }
  AB.cue = abLineAt(AB.t);
}
function abLineAt(t) {  // the line at time t and the seconds into its audio; in the pause after a line, the next line's start
  const L = abLines(), n = Math.min(L.length, lines().length); let i = 0;
  L.forEach((x, k) => { if (k < n && x.start_s <= t) i = k; });
  const x = L[i], at = t - x.start_s;
  if (x.estimated || at <= 0.05) return {i, at: 0};  // a line not made yet starts at its start
  if (at >= x.dur_s - 0.05) return i + 1 < n ? {i: i + 1, at: 0} : {i, at: 0};
  return {i, at};
}
function abCueOf(i) { const c = AB.cue; AB.cue = null; return c && c.i === i ? c.at : undefined; }  // where Play All starts in line i (once)
function abKey(e) {  // keys on the strip; true when one was handled
  const ln = e.target.closest(".ab-ln");
  if (ln) {
    const i = +ln.dataset.line;
    if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
      e.preventDefault(); const j = Math.max(0, Math.min(abLines().length - 1, i + (e.key === "ArrowLeft" ? -1 : 1)));
      select(j); $("abbody").querySelector(`.ab-ln[data-line="${j}"]`)?.focus(); return true;
    }
    if (e.key === "Enter") { e.preventDefault(); select(i, true); return true; }
    if (e.key === " ") { e.preventDefault(); select(i); play(i); return true; }
    return false;
  }
  if (!abClipSel()) return false;
  if (e.key === "Delete" || e.key === "Backspace") { e.preventDefault(); pjDelClip(PJ.sel); return true; }
  if (e.key === "Escape") { e.preventDefault(); pjSelect(null); return true; }
  return false;
}
// ---- the playhead: the playing line's start and how far into it the player is (between two lines of Play All, the
// pause); playing from a time on the strip starts that line from the same moment of its audio
async function abPlayAt(t) {
  const L = abLines(); if (!L.length || !lines().length) return;
  const {i, at} = abLineAt(t);
  if (PLAYALL) {  // Play All again, from there, once the one running has stopped
    stopPlayAll();
    for (let k = 0; PLAYALL_LOOP && k < 100; k++) await new Promise(r => setTimeout(r, 30));
    if (PLAYALL_LOOP) return select(i, true, "playhead");
  }
  AB.selected = i; AB.t = L[i].start_s + at; abHead();
  select(i, true, "playhead");
  if (i === lines().length - 1) play(i, at); else { AB.cue = {i, at}; playAll(); }  // Play All goes from the selected line, from the cue
}
function abNow(at) {  // the playing line's start and how far into it the player is on the audio clock (now, or at `at`): before a start it waits for, in the pause before it; after its end, in the pause after it, up to the next line's start
  const x = abLines()[PLAY_I]; if (!x) return AB.t;
  const nx = abLines()[PLAY_I + 1], pos = at == null ? PLAYER.position : PLAYER.positionAt(at);
  return Math.max(0, Math.min(x.start_s + pos, nx ? nx.start_s : x.start_s + x.dur_s));
}
function abLive() { const p = PLAYER; return (PLAY_I != null && !p.paused && !p.ended) || (PLAYALL && !PLAYALL_PAUSED); }
function abPlayState() {  // from markPlaying: a line started, paused or ended
  if (PJ.listen && abLive()) pjPause();
  if (AB.monitor && PLAY_I != null) PLAYER.monitor(AB.monitor);
  studioUI.views.syncStrip?.();
  if (!abLive()) return abMusicStop();
  if (!AB.raf) AB.raf = requestAnimationFrame(abTick);
}
function abTick() {
  AB.raf = 0;
  const p = PLAYER, playing = PLAY_I != null && !p.paused && !p.ended;
  if (PLAY_I != null && abLines()[PLAY_I]) { AB.t = abNow(); abHead(true); if (playing) abMusicSync(AB.t); }
  if (abLive()) AB.raf = requestAnimationFrame(abTick);
}
// Solo is an audition, never a track edit. Keep the voice running silently as
// the clock for a soloed layer, so changing the comparison never seeks the line.
function abHasAudio(track) {
  return abMixReady() && Object.values(pjClips()).some(c => (!track || c.track === track) && pjTake(c));
}
function abHasMix(track) {
  return abHasAudio(track) || !!(!track && AB.open && abBook() && abChapterShown() && chapterStereo(AB.lay));
}
function abMonitor(target, redraw = true) {
  AB.monitor = target && abHasMix(target.track) ? target : null;
  if (PLAY_I != null) PLAYER.monitor(AB.monitor);
  abMusicStop();
  if (abLive() && PLAY_I != null) abMusicSync(abNow());
  if (redraw) abRender();
}
// the chapter's Music and Sounds heard under the narration (pjSchedule, as the Projects view plays them), on the
// narration's clock: placed from where the narration is when they start. Started again only when the narration has
// moved on without them: Play All waited for a line still being made, or played from another place.
function abMusicSync(t) {
  if (AB.monitor?.narration || !abHasAudio()) return abMusicStop();
  const m = AB.mus, ctx = pjCtx();
  if (m && m.gen === PJ.gen && (m.at == null || Math.abs(m.t0 + ctx.currentTime - m.at - t) < 0.05)) return;  // one clock: apart only after a wait
  if (ctx.state === "suspended") ctx.resume();
  pjHalt(); const gen = ++PJ.gen; AB.mus = {gen, t0: t, at: null};
  pjSchedule(t, gen, abNow).then(at => { if (AB.mus && AB.mus.gen === gen) { if (at == null) AB.mus = null; else Object.assign(AB.mus, {t0: abNow(at), at}); } });
}
function abMusicStop() { if (AB.mus) { AB.mus = null; pjHalt(); } }
// ---- the chapter's Music and Sounds stay with the lines they were placed under (the project anchors them): asked
// when the lines are somewhere else or a clip is, whether any is somewhere else than the page has it
function abFollow() {
  const ch = abBook(); if (!ch || !abPj() || !AB.lay) return;
  const sig = AB.pid + JSON.stringify([abLines().map(x => [x.start_s, x.text]), Object.values(pjClips()).map(c => [c.id, pjStart(c)])]);
  if (sig === AB.fsig) return;
  AB.fsig = sig; clearTimeout(AB.ftimer);
  if (!Object.keys(pjClips()).length) return;
  AB.ftimer = setTimeout(async () => {
    if (ch !== abBook() || !abPj()) return;
    const starts = Object.fromEntries(Object.values(pjClips()).map(c => [c.id, pjStart(c)]));
    let r; try { r = await pjApi("POST", abUrl(ch, "/extras/follow"), {starts}); } catch (e) { return; }  // a server without it: they stay where they are
    if (!r.moved || abBook() !== ch || !abPj()) return;
    await pjLoad();
    toast(tn(r.moved, "1 clip moved with its line", "{n} clips moved with their lines"), 3000);
  }, 250);
}
// ---- adding: a file (on the Music or the Sounds track, at the selected line), or an Add task where a model can do it
async function abEnsure(kind) {  // the chapter's project of Music and Sounds, made the first time; the id of a track of `kind`
  const ch = abBook(); if (!ch || !abChapterShown()) return null;
  const current = () => abChapterShown() && abBook() === ch;
  if (!abPj()) {
    try {
      const p = await pjApi("POST", abUrl(ch, "/extras"), {music: abKindName("music"), sounds: abKindName("effects")});
      if (!current()) return null;
      AB.pid = p.id; abUse(p.id); PJ.p = p;
    }
    catch (e) { toast(t("Could not add the tracks: {err}", {err: e.message}), 5000); return null; }
  }
  if (!kind) return PJ.id;
  // Match the backing picker. A dedicated ambience lane is not a generic sound-effects lane.
  const lanes = pjTracks().filter(x => x.kind === kind && (!x.layer || x.layer === kind) &&
    x.layout === "anchored" && !pjLocked(x) && !x.approved && !x.solo && !x.mute);
  const empty = lanes.filter(x => !x.clips.length && !x.gain_db);
  const tr = empty.find(x => x.layer === kind) || empty[0] || lanes[0];
  if (tr) return tr.id;
  const pid = PJ.id;
  try {
    const track = await pjApi("POST", pjUrl("/tracks"), {name: abKindName(kind), kind, layout: "anchored"});
    return current() && PJ.id === pid ? track.id : null;
  }
  catch (e) { toast(t("Could not add the tracks: {err}", {err: e.message}), 5000); return null; }
}
async function abAddTrack(kind) {  // Add Track on the strip: the Projects view's, in the chapter's project (made first, with Music and Sounds, when it has none)
  const ch = abBook(), pid = await abEnsure(null);
  if (pid && pid === PJ.id && ch === abBook() && abChapterShown()) await pjAddTrack(kind, abKindName(kind));
}
async function abImport(kind, files, tid, start) {
  if (!files || !files.length) return;
  const ch = abBook(), x = abLines()[SEL[MODE]];
  tid ||= await abEnsure(kind);
  if (!tid || !ch || ch !== abBook() || !abChapterShown() || PJ.id !== AB.pid) return;
  await pjImport(files, tid, start ?? (x ? x.start_s : 0));
}
// Proposals pick exactly one file and re-bind the validated line after the OS dialog closes.
// Never let an earlier dialog import into the chapter that happens to be visible later.
function abPickForLine(kind, start, check) {
  const ch = abBook(), selection = SEL[MODE], picker = document.createElement("input");
  picker.type = "file"; picker.accept = "audio/*";
  const valid = () => ch && ch === abBook() && abChapterShown() && selection === SEL[MODE] && !abClipSel() &&
    !BUSY && BJOB?.state !== "running" &&
    !PJ.busy && !PJ.drag && !document.querySelector("dialog[open]") &&
    ![bookWriter, ownWriter].some(w => w && (w.dirty() || w.pending));
  picker.onchange = async () => {
    const file = picker.files?.[0]; if (!file) return;
    if (!valid()) return bookProposalChanged();
    const before = await check();
    if (!before || !valid()) return bookProposalChanged();
    const track = await abEnsure(kind);
    if (!track || !valid() || !abMixReady()) return bookProposalChanged();
    const after = before.track ? before : await check(true);
    if (after?.track !== track || !valid() || !abMixReady() || pjLocked(pjTracks().find(t => t.id === track))) return bookProposalChanged();
    await pjImport([file], track, start, after.projectRevision);
    if (valid() && abMixReady() && !AB.open && !PJ.importErr) abToggle(true);
  };
  picker.click();
}
function abPick(kind) { $("abaddmenu").hidePopover(); pjFileAt({strip: true}, kind); }  // at the selected line, on the first track of its kind
async function abAdds() {  // the Add tasks offered on the strip (none on a server without intents: files only)
  let list = [];
  try { const r = await pjApi("GET", "/api/intents" + (abPj() ? `?project=${encodeURIComponent(PJ.id)}` : "")); list = Array.isArray(r) ? r : (r && r.intents) || []; }
  catch (e) { list = []; }
  const mine = list.filter(x => x.group === "add" && (AB_ADD.includes(x.id) || (x.plugin && AB_MAKES[(x.ops || []).at(-1)])));
  mine.forEach(x => { if (x.plugin) AB_KIND[x.id] = AB_MAKES[x.ops.at(-1)]; });  // on Music or on Sounds, as the studio's own
  return mine;
}
async function abAddMenu() {
  const menu = $("abaddmenu"); if (menu.matches(":popover-open")) return menu.hidePopover();
  const ch = abBook();
  const mine = await abAdds();
  if (!ch || abBook() !== ch || !abChapterShown()) return;
  $("abaddintents").innerHTML = mine.length ? "<hr>" + pjIntentItems(mine, null) : "";
  openPop(menu, $("abadd"), "right");
}
async function abIntent(id, at) {  // what it makes goes on the chapter's own Music or Sounds track: at the selected line (as a file does), or where a right click was (at: {at, track})
  const ch = abBook(), x = abLines()[SEL[MODE]];
  const track = (at && at.track) || await abEnsure(AB_KIND[id]); if (!track) return;
  await pjIntents();
  if (ch !== abBook() || !abPj()) return;
  pjIntent(id, {track, values: {start_s: at ? at.at : x ? r3(x.start_s) : 0}});
}
// ---- what a template set up under a chapter of your own (templates/__init__.py, its "todo"): its music and sounds, each
// offered as a chip on the strip's head until it is made or removed. A chip opens its Add task, filled in, at its place:
// under the first line, after the last, under the whole chapter, or under the line a cue of the script comes before
// (found again by its first words when the script was changed, else by its number)
function abTodo() { return MODE === "own" && OWNCH && OWNCH === abBook() && PJ.list != null ? OWNCH.todo || [] : []; }
function abTodoRender() {
  const box = $("abtodo"), list = abTodo();
  box.hidden = !list.length;
  if (!list.length) return box.innerHTML = "";
  box.innerHTML = `<span class="lbl">${esc(t("strip|Set Up"))}</span>`
    + (list.length > 1 ? `<button class="btn all" data-todoall title="${esc(t("Make everything set up here, as one plan you see before it runs"))}">${esc(t("Make All"))}</button>` : "")
    + list.map((x, i) => `<span class="chip"><button class="go" data-todo="${i}" title="${esc(t("Make “{what}”: opens it ready to make, under its line", {what: x.prompt}))}">${ic(x.task === "add-music" ? "wave" : "sparkles")}<span>${esc(x.prompt)}</span></button><button class="x" data-todox="${i}" title="${esc(t("Remove it from Set Up"))}" aria-label="${esc(t("Remove it from Set Up"))}">${ic("x")}</button></span>`).join("");
}
function abTodoAt(x, L) {  // where (and how long) what was set up goes, in the chapter's lines as the strip has them now
  const norm = v => String(v || "").replace(/\s+/g, " ").trim();
  if (x.at === "start") return {at: L[0].start_s, dur: x.dur_s};
  const last = L[L.length - 1], end = last.start_s + last.dur_s;
  if (x.at === "end") return {at: end, dur: x.dur_s};
  if (x.at === "under") return {at: 0, dur: OWNCH && OWNCH.target_s ? Math.ceil(OWNCH.target_s) : Math.max(x.dur_s, Math.ceil(abTotal()))};  // the piece's length: its target when it has one
  const q = norm(x.quote), k = q ? L.findIndex(l => norm(l.text).startsWith(q)) : -1, l = L[k >= 0 ? k : Math.min(x.line || 0, L.length - 1)];
  return {at: x.at === "after" ? l.start_s + l.dur_s : l.start_s, dur: x.dur_s};
}
const TODO_KIND = {"add-music": "music", "add-effect": "sfx"};  // what a template set up -> the kind of model that makes it
const abTodoNeeds = (list, run) => { const n = OWNCH.chapter.n;
  return needKinds([...new Set(list.map(x => TODO_KIND[x.task]).filter(Boolean))], t("What the template set up"), {still: () => MODE === "own" && OWNCH && OWNCH.chapter.n === n, run}); };
async function abTodoMake(i) {
  const ch = OWNCH, x = abTodo()[i]; if (!x) return;
  if (!(await abTodoNeeds([x], () => abTodoMake(i)))) return;
  if (!AB.open) abToggle(true);
  await abLoad(true);
  const L = abLines();
  if (!L.length) return toast(t("Split into Lines first: the music and sounds go under the lines."), 5000);
  const track = await abEnsure(AB_KIND[x.task]); if (!track || OWNCH !== ch) return;
  const {at, dur} = abTodoAt(x, L);
  await pjIntents(); pjIntent(x.task, {track, todo: {n: ch.chapter.n, i}, values: {prompt: x.prompt, dur_s: dur, start_s: r3(at)}});
}
async function abTodoMakeAll() {  // everything the template set up, as one plan with one Run (after Generate All, or Make All)
  const ch = OWNCH, list = abTodo().slice(); if (!list.length) return;
  if (!(await abTodoNeeds(list, abTodoMakeAll))) return;
  if (!AB.open) abToggle(true);
  await abLoad(true);
  const L = abLines();
  if (!L.length) return toast(t("Split into Lines first: the music and sounds go under the lines."), 5000);
  const rows = [], steps = [];
  try {
    await pjIntents();
    for (const x of list) {
      const track = await abEnsure(AB_KIND[x.task]); if (!track || OWNCH !== ch) return;
      const {at, dur} = abTodoAt(x, L);
      const r = await pjApi("POST", pjUrl(`/intents/${encodeURIComponent(x.task)}/plan`), {track, params: {prompt: x.prompt, dur_s: dur, start_s: r3(at)}});
      await pjCaps();
      steps.push(...(r.plan || [])); rows.push(...pjPlanRows(r));
    }
  } catch (e) { return toast(t("Could not make the plan: {err}", {err: e.message}), 6000); }
  showPlan(rows, async () => {
    await pjRunPlan(steps, rows);
    for (let i = list.length - 1; i >= 0; i--) await abTodoDone(ch.chapter.n, i, true);  // from the last: an index names what is left
  });
}
async function abTodoDone(n, i, quiet) {
  let r; try { r = await pjApi("DELETE", `/api/books/${OWN_BOOK}/chapters/${n}/todo/${i}`); }
  catch (e) { if (!quiet) toast(t("Could not remove it: {err}", {err: e.message}), 5000); return; }
  if (OWNCH && OWNCH.chapter.n === n) { OWNCH.todo = r.todo || []; abTodoRender(); }
}
// ---- a length target (a template's target_s, e.g. a 30-second advert): the reading against it, and Fit, which sets the
// lines' speed so the reading lasts that long (the pauses between lines stay as they are)
function abTarget() { return MODE === "own" && OWNCH && OWNCH === abBook() && OWNCH.target_s ? OWNCH.target_s : null; }
const abFmtS = v => (Math.round(v * 10) / 10).toFixed(1);
function abTargetRender() {
  const box = $("abtarget"), T = abTarget();
  box.hidden = !T; if (!T) return;
  if (document.activeElement !== $("abtargets")) $("abtargets").value = Math.round(T * 10) / 10;
  const lay = AB.lay, st = $("abtargetst"), fit = $("abtargetfit");
  const read = lay && lay.lines && lay.lines.length ? lay.duration_s : null, off = read == null ? 0 : read - T;
  const est = lay && lay.estimated ? "≈" : "";
  st.textContent = read == null ? "" : Math.abs(off) < 0.5 ? t("{est}{s} s: on target", {est, s: abFmtS(read)})
    : off > 0 ? t("{est}{s} s: {d} s over", {est, s: abFmtS(read), d: abFmtS(off)}) : t("{est}{s} s: {d} s short", {est, s: abFmtS(read), d: abFmtS(-off)});
  st.classList.toggle("off", read != null && Math.abs(off) >= 0.5);
  fit.hidden = read == null || Math.abs(off) < 0.5;
  fit.disabled = !speedOK();
  fit.title = speedOK() ? t("Change the lines' speed so the reading lasts {s} s; lines that change are generated again", {s: abFmtS(T)})
    : t("The speech model in use has no speed control: change the words to fit.");
}
async function abTargetSet() {
  const ch = OWNCH, v = $("abtargets").value.trim(), s = v === "" ? null : +v;
  if (!ch || (s != null && !(s >= 1 && s <= 3600))) return abTargetRender();
  let r; try { r = await pjApi("PUT", `/api/books/${OWN_BOOK}/chapters/${ch.chapter.n}/target`, {target_s: s}); }
  catch (e) { toast(t("Could not set the target: {err}", {err: e.message}), 5000); return abTargetRender(); }
  const was = ch.target_s;
  if (OWNCH === ch) { ch.target_s = r.target_s; abTargetRender(); }
  if (OWNCH === ch && was && r.target_s && Math.abs(was - r.target_s) >= 0.05) abBedFollow(was, r.target_s);
}
// the music bed under the whole piece follows the target: the Music clip that starts at the top and lasts the old target
// (as the template's bed is made, or as it was fitted before). Shorter: it is trimmed. Longer: music is not stretched, so
// it is made again at the new length, as a new take of the same clip (the one it had stays among its takes), when asked.
const BED_FADE = 2;  // seconds of fade-out where a bed is cut short (a quarter of it, for a very short one)
async function abBedFollow(was, now) {
  if (!AB.pid || PJ.list == null) return;  // no Music yet: a bed still to make (Set Up) is made at the target
  if (!abPj()) { if (!AB.open) abToggle(true); await abLoad(true); }
  if (!abPj()) return;
  const bed = Object.values(pjClips()).find(c => (c.kind === "music" || (pjTrackOf(c) || {}).kind === "music") && c.status === "ok"
    && pjStart(c) < 0.5 && Math.abs(pjDur(c) - was) < 1);
  if (!bed) return;
  const from = pjTrim(bed), full = pjFull(bed), has = Number.isFinite(full) ? full - from : pjDur(bed);
  if (now <= has + 0.05) {  // cut short of its own ending: its last seconds fade out
    const cut = now < has - 0.05, fade = cut ? r3(Math.min(BED_FADE, now / 4)) : 0;
    await pjClipSet(bed.id, {trim: {start_s: r3(from), end_s: r3(from + Math.min(now, has)), fade_out_s: fade}});
    return toast(t("The music bed now lasts {s} s, as the target.", {s: abFmtS(now)}), 5000);
  }
  if (!(await ask(t("Make the music bed again at {s} s?", {s: abFmtS(now)}),
      t("The bed is {had} s long, and music is not stretched: it is made again at the new length, as a new take of the same clip (the one it has stays among its takes).", {had: abFmtS(has)}),
      t("Make It")))) return;
  await pjClipSet(bed.id, {trim: {start_s: 0, end_s: null, fade_out_s: 0}});
  try { await pjRunPlan([{op: "music/1", clip: bed.id, args: {dur_s: Math.ceil(now)}}], [{what: t("Make the music bed again, {s} s long", {s: Math.ceil(now)})}]); }
  catch (e) { toast(t("Could not make the music bed again: {err}", {err: e.message}), 6000); }
}
async function abTargetFit() {
  const T = abTarget(), lay = AB.lay, L = lines(); if (!T || !speedOK()) return;
  if (!lay || !lay.lines || !lay.lines.length || lay.lines.length !== L.length) return toast(t("Split into Lines first: the music and sounds go under the lines."), 5000);
  const gaps = lay.lines.reduce((a, x) => a + (x.gap_s || 0), 0), speech = lay.duration_s - gaps, want = T - gaps;
  if (want < 1) return toast(t("The pauses between the lines alone are longer than the target: shorten the text."), 6000);
  const f = speech / want, LO = 0.5, HI = 1.5;
  const asked = L.map(l => (l.speed ?? 1) * f), capped = asked.some(v => v < LO || v > HI);
  const next = asked.map(v => Math.min(HI, Math.max(LO, Math.round(v * 100) / 100)));
  const moved = L.filter((l, k) => next[k] !== (l.speed ?? 1));
  if (!moved.length) return toast(t("The lines are already as fast or as slow as they can be."), 5000);
  const heard = moved.filter(l => l.res).length;
  if (heard && !(await ask(t("Fit the reading to {s} s?", {s: abFmtS(T)}),
      tn(heard, "1 line with audio changes speed: it is generated again when you generate.", "{n} lines with audio change speed: they are generated again when you generate."), t("Fit")))) return;
  L.forEach((l, k) => { if (next[k] !== (l.speed ?? 1)) { l.speed = next[k]; l.res = null; } });
  render(); abChanged(true);
  toast(capped ? t("Fitted as far as the speed goes (0.5× to 1.5×): change the words to come closer.") : t("Fitted: the lines now read at {speed}. Generate to hear it.", {speed: (Math.round(100 * next.reduce((a, v) => a + v, 0) / next.length) / 100) + "×"}), 7000);
}
$("abtargets").onchange = abTargetSet;
$("abtargetfit").onclick = abTargetFit;
$("abtodo").onclick = e => {
  if (e.target.closest("[data-todoall]")) return abTodoMakeAll();
  const x = e.target.closest("[data-todox]"); if (x) { e.stopPropagation(); return OWNCH && abTodoDone(OWNCH.chapter.n, +x.dataset.todox); }
  const b = e.target.closest("[data-todo]"); if (b) abTodoMake(+b.dataset.todo);
};
$("abbtn").onclick = () => abToggle();
$("abzin").onclick = () => abZoom(1.5); $("abzout").onclick = () => abZoom(1 / 1.5); $("abfit").onclick = () => abZoom(0);
$("abadd").onclick = () => abAddMenu();
$("ab-music").onclick = () => abPick("music"); $("ab-sound").onclick = () => abPick("effects");
$("abaddmenu").addEventListener("click", e => { const b = e.target.closest("[data-intent]"); if (!b) return; $("abaddmenu").hidePopover(); abIntent(b.dataset.intent); });
$("abbody").addEventListener("pointerdown", abPointer);
$("abbody").addEventListener("contextmenu", pjContext);
pjDropZone($("abstrip"), () => AB.open && !!abBook() && PJ.list != null, (files, row, px) =>  // on the track dropped on; on the narration, Music
  abImport(row && row.dataset.kind === "effects" ? "effects" : "music", files, row && row.dataset.tid && abPj() ? row.dataset.tid : null, px == null ? undefined : Math.max(0, px / AB.pps)));
// Only width changes affect the time scale. Resizing the panel vertically
// must not follow the selection or rebuild waveforms during a drag.
let abWidth = 0;
pjOnResize($("abbody"), () => {
  const width = $("abbody").clientWidth;
  if (width === abWidth) return;
  abWidth = width;
  if (width && AB.open && AB.lay) abRender();
});
// ---- end of the chapter's timeline strip
// ---- end of Projects
