// ---- how a direction reaches the speech model (per browser): the line's own settings, a real clip to copy, or a clip only where one fits
const DIRECT_HELP = () => ({
  words: t("For {model}, which is directed in words. The director reads the whole text, then gives each character line a few words on how it is said (“slightly slower, soft voice”), or none for an ordinary line. Edit them in the inspector.", {model: voxName()}),
  clips: t("Each line copies the delivery of one of the voice's real clips: the narrator's own way of saying it, when the voice has a clip like it."),
  mood: t("{model} takes a mood by name. The director reads the whole text, then gives each line a mood and how strong it is, or none for an ordinary line.", {model: voxName()}),
  "": t("{model} takes no direction: it speaks each line in its own way.", {model: voxName()}),
});
// The speech model's manifest says how it is directed ("": it takes no direction). The menu shows that and cannot be changed.
const directMode = () => INFO?.facts?.direct ?? (vox() ? "words" : "clips");
function showDirectMode() {
  const sel = $("m-direct");
  $("dirkv").style = ["words", "clips"].includes(directMode()) ? "" : "display:none";  // the help says it all for the others
  sel.value = directMode(); sel.disabled = vox();
  [...sel.options].forEach(o => { o.disabled = vox() ? o.value !== "words" : o.value === "words"; o.hidden = !vox() && o.value === "words"; });
  $("m-direct-help").textContent = DIRECT_HELP()[directMode()];
  showStrength();
  showRefClips();
  showIdle();
}
// ---- how long the speech model stays loaded without a line (one setting of the server's; the plugins' pool unloads it)
const IDLE_CHOICES = [300, 900, 1800, 3600, 0];
function showIdle() {
  const known = !!INFO && INFO.idle_unload_s != null;
  [$("m-idle"), $("m-idle-l"), $("m-idle-help")].forEach(el => el.hidden = !known);
  if (!known) return;
  const cur = INFO.idle_unload_s, def = INFO.idle_unload_default ?? 1800;
  const label = v => v === 0 ? t("Never") : v < 3600 ? t("After {n} min idle", {n: Math.round(v / 60)}) : t("After {n} h idle", {n: +(v / 3600).toFixed(1)});
  const opts = IDLE_CHOICES.includes(cur) ? IDLE_CHOICES : [...IDLE_CHOICES.slice(0, -1), cur, 0].sort((a, b) => (a || 1e9) - (b || 1e9));
  $("m-idle").innerHTML = opts.map(v => `<option value="${v}">${label(v)}${v === def ? " " + t("(default)") : ""}</option>`).join("");
  $("m-idle").value = String(cur);
  $("m-idle-help").textContent = t("{model} holds about {gb} GB while loaded. After this long without a line it is unloaded, and the next line takes a few seconds longer.",
    {model: voxName(), gb: INFO.facts && INFO.facts.memory_gb != null ? +INFO.facts.memory_gb.toFixed(1) : "?"});  // its manifest's memory figure
}
async function setIdle(v) {
  if (!INFO || INFO.idle_unload_s == null || v === INFO.idle_unload_s) return showIdle();
  try { Object.assign(INFO, await api("/api/idle_unload", {seconds: v})); showIdle(); }
  catch (e) { toast(t("Could not set when the model is unloaded: {err}", {err: e.message}), 5000); showIdle(); }
}
$("m-idle").onchange = e => setIdle(+e.target.value);
// ---- how many clips of a voice the model hears for a line, and how many lines of a chapter it makes at once (settings
// of the server's: Clips per line, Batch): shown for a model whose manifest takes more than one clip (refs max) or has a
// batch option
function showRefClips() {
  const refs = !!INFO && (INFO.facts?.refs || 1) > 1 && INFO.ref_clips != null, batch = !!INFO && fact("batch") && INFO.batch != null;
  $("refbox").hidden = !refs && !batch;
  ["voice-h", "refkv", "m-refs-help"].forEach(id => $(id).hidden = !refs);
  ["chapters-h", "batchkv", "m-batch-help"].forEach(id => $(id).hidden = !batch);
  const m = {model: voxName()};
  if (refs) {
    const sel = $("m-refs"), top = Math.min(INFO.ref_clips_max || 5, INFO.facts.refs), def = INFO.ref_clips_default || 3;
    sel.innerHTML = Array.from({length: top}, (_, k) => k + 1).map(n => `<option value="${n}">${
      n === 1 ? t("1: the line's clip only") : n === def ? t("{n} (default)", {n}) : n}</option>`).join("");
    sel.value = String(INFO.ref_clips);
    $("m-refs-help").innerHTML = modelNote("refs") ? rich(modelNote("refs")) : esc(t("How many of the voice's clips {model} hears per line.", m));
  }
  if (batch) {
    const bsel = $("m-batch"), bdef = INFO.batch_default;
    bsel.innerHTML = (INFO.batches || [INFO.batch]).map(n => `<option value="${n}">${
      n === 1 ? t("1: one line at a time") : n === bdef ? t("{n} (default)", {n}) : n}</option>`).join("");
    bsel.value = String(INFO.batch);
    $("m-batch-help").innerHTML = modelNote("batch") ? rich(modelNote("batch")) : esc(t("Lines of a chapter {model} makes at once.", m));
  }
}
async function setBatch(n) {
  if (!INFO || INFO.batch == null || n === INFO.batch) return showRefClips();
  try { Object.assign(INFO, await api("/api/batch", {n})); showRefClips(); }
  catch (e) { toast(t("Could not set the batch: {err}", {err: e.message}), 5000); showRefClips(); }
}
$("m-batch").onchange = e => setBatch(+e.target.value);
async function setRefClips(n) {
  if (!INFO || INFO.ref_clips == null || n === INFO.ref_clips) return showRefClips();
  try {
    const r = await api("/api/ref_clips", {n});
    Object.assign(INFO, r);
    let k = 0; Object.values(LINES).forEach(L => L.forEach(l => {
      if (l.res && !l.support_ref_id) { l.res = null; k++; }  // fixed pairs keep the same audio
    }));
    showRefClips(); render();
    toast(k ? tn(k, "Voice clips {c}: 1 line is generated again when it is next played.", "Voice clips {c}: {n} lines are generated again when they are next played.", {c: r.ref_clips})
            : t("Voice clips {c}. It applies to lines generated from now on.", {c: r.ref_clips}), 4000);
  } catch (e) { toast(t("Could not set the voice clips: {err}", {err: e.message}), 5000); showRefClips(); }
}
$("m-refs").onchange = e => setRefClips(+e.target.value);
// ---- how strongly every line's direction is applied: one setting of the server's, for every line (tts/degree.py).
// IndexTTS takes numbers and applies that share of them; VoxCPM2 and Drama 3 take words, so there it moves in steps.
const strengthLevel = v => v <= 0 ? "none" : v < 0.5 ? "light" : v < 0.9 ? "less" : "written";  // the steps of tts/degree.py
const hasDirection = l => !!(l.words || l.delivery_id || hasMood(l));
function wordsStrength() {  // the inspector, for a line directed in words: what the Strength under Models does to them
  const v = INFO.direction ?? 1, lv = strengthLevel(v), m = {model: voxName()};
  return lv === "none" ? t("Strength under Models is 0%: the words are not given to {model}.", m)
    : lv === "written" ? t("The words reach {model} as written. Change it under Models > Direction > Strength.", m)
    : lv === "less" ? t("The words reach {model} with “very” dropped and feelings slight. Change it under Models > Direction > Strength.", m)
    : t("The words reach {model} with every part slight. Change it under Models > Direction > Strength.", m);
}
function showStrength(v) {
  const el = $("m-strength"), known = INFO && INFO.direction != null;  // a studio started before the setting existed has none
  v = v ?? (known ? INFO.direction : 1);
  el.value = v; el.disabled = !known; $("m-strength-v").textContent = pct(v);
  const lv = strengthLevel(v), m = {model: voxName()};
  $("m-strength-help").textContent = !known ? t("The strength needs a newer studio server than the one running. Restart the studio, then reload this page.")
    : lv === "none" ? t("No direction: every line is read in the voice's usual way.")
    : !vox() ? t("Every line's mood or delivery clip is applied at this share of its own strength.")
    : lv === "written" ? t("{model} takes words, so this moves in steps. Here: the words as written.", m)
    : lv === "less" ? t("{model} takes words, so this moves in steps. Here: “very” is dropped and feelings are slight.", m)
    : t("{model} takes words, so this moves in steps. Here: every part is slight.", m);
}
async function setStrength(v) {
  if (!INFO || INFO.direction == null || v === INFO.direction) return showStrength();
  try {
    const r = await api("/api/direction", {strength: v});
    Object.assign(INFO, r);
    let n = 0; Object.values(LINES).forEach(L => L.forEach(l => { if (hasDirection(l) && l.res) { l.res = null; n++; } }));  // their audio was made at another strength
    showStrength(); render();
    toast(n ? tn(n, "Direction strength {pct}: 1 directed line is generated again when it is next played.", "Direction strength {pct}: {n} directed lines are generated again when they are next played.", {pct: pct(r.direction)})
            : t("Direction strength {pct}. It applies to lines generated from now on.", {pct: pct(r.direction)}), 4000);
  } catch (e) { toast(t("Could not set the strength: {err}", {err: e.message}), 5000); showStrength(); }
}
$("m-strength").oninput = e => showStrength(+e.target.value);
$("m-strength").onchange = e => setStrength(+e.target.value);
$("m-strength").ondblclick = () => setStrength(INFO && INFO.direction_default != null ? INFO.direction_default : 0.8);
$("m-direct").onchange = e => { pref("direction", e.target.value); showDirectMode(); };
showDirectMode();
const STORY = new WeakMap();  // the director's summary of a chapter, per line list (a new split makes a new list)
let STORY_OPEN = false;
function storyBox() {
  const st = STORY.get(lines()); if (!st || !st.summary) return "";
  return `<details class="story" ${STORY_OPEN ? "open" : ""} ontoggle="STORY_OPEN = this.open"><summary>${t("Story context")}</summary>
    <p>${esc(st.summary)}</p>${st.tone ? `<p class="small">${esc(t("Tone: {tone}", {tone: st.tone}))}</p>` : ""}
    ${(st.characters || []).length ? `<ul>${st.characters.map(c => `<li><b>${esc(c.name)}</b> ${esc(c.about)}</li>`).join("")}</ul>` : ""}
    <p class="small">${t("The director read the whole chapter first and sees this with every passage.")}</p></details>`;
}
function wordsBox(l, i) {  // VoxCPM2 or Drama 3: the words given to the model with the line, from the director or typed; editable
  const head = `<label class="small" for="w-${i}">${t("Words")}</label>
    <textarea class="field" rows="3" id="w-${i}" placeholder="${t("none: the voice's ordinary way")}"
      aria-label="${t("Words for {model}: how the line is said", {model: voxName()})}" onfocus="bindWords(this, ${i})"
      title="${t("How the line is said: feeling, then loudness, pitch or pace (e.g. firm, assured tone, a little faster). Accent, age and timbre come from the voice's clip.")}">${esc(l.words || "")}</textarea>
    <div class="kv">
      <span>${t("Starts with")}</span><select class="field" aria-label="${t("Sound at the start of the line")}" title="${t("A sound before the line, such as a sigh or a laugh")}" onchange="setSound(${i}, this.value)">${soundOptions(l.sound)}</select></div>`;
  if (!modelNote("style_text")) return head;  // what the words do, as the model's manifest says it ([op.notes] style_text; VoxCPM2: measured)
  return head + `<details class="small" style="line-height:1.45"><summary>${t("What works (measured)")}</summary>
      ${rich(modelNote("style_text"))}</details>`;
}
const soundLabel = k => (INFO && INFO.sound_labels && INFO.sound_labels[k]) || k;  // Drama 3: its own point tag for the director's marker
// (a line may have a marker that is not listed because another one is the same sound to the model: that one is shown)
const soundOptions = sel => `<option value="none">${t("no sound")}</option>` + (INFO && INFO.sounds || []).map(k => `<option value="${esc(k)}" ${k === sel || sel && soundLabel(k) === soundLabel(sel) ? "selected" : ""}>[${esc(soundLabel(k))}]</option>`).join("");
function setSound(i, v) {  // VoxCPM2: one of its own markers at the start of the line ("[sigh]")
  const l = lines()[i]; l.sound = v === "none" ? "" : v; stale(i);
  if (isW(l.sheet)) l.sheet = {...l.sheet, sound: l.sound || "none"};
  render();
}
const composingWords = new WeakSet();
function bindWords(field, i) {
  const line = lines()[i], listeners = new AbortController();
  const events = {signal: listeners.signal};
  field._wordLine = line;
  // Keep browser selection and undo on the original input. Persist only
  // committed text, never the intermediate spelling from an input method.
  let original;
  const request = () => JSON.stringify([INFO.speech, INFO.bank?.current, ttsBody(line)]);
  function edit() {
    if (!field.isConnected || lines()[i] !== line || composingWords.has(line)) return;
    const words = field.value.trim().replace(/\s*[\r\n]+\s*/g, " ").replace(/^[(\uFF08]|[)\uFF09]$/g, "");
    if (words === (line.words || "")) return;
    original ??= {words: line.words, sheet: line.sheet, res: line.res, request: request()};
    line.words = words;
    if (!line.res && words === (original.words || "") && request() === original.request) {
      // Undo back to the unchanged recording, including its original sheet.
      line.sheet = original.sheet;
      line.res = original.res;
    } else {
      stale(i);
      if (isW(line.sheet)) line.sheet = {...line.sheet, words};
      else if (!line.sheet && words) line.sheet = {mood: "neutral", mood2: "neutral", mix: "none", strength: "light", rate: "normal", f0: "normal", loud: "normal", pitch: 0, volume: 0, hold: "none", phrases: [], why: "typed by hand", words};
    }
    linesChanged(); updateRow(i); renderInspector();
  }
  field.addEventListener("compositionstart", () => composingWords.add(line), events);
  field.addEventListener("compositionend", () => { composingWords.delete(line); edit(); }, events);
  field.addEventListener("input", e => { if (!e.isComposing) edit(); }, events);
  field.addEventListener("blur", () => {
    composingWords.delete(line);
    listeners.abort();
    delete field._wordLine;
    // Avoid replacing a button between pointerdown and its click.
    if (PTR_DOWN) addEventListener("pointerup", () => requestAnimationFrame(renderInspector), {once: true});
    else requestAnimationFrame(renderInspector);
  }, events);
}
// Suggestions may arrive after a user has edited the direction, corrected a
// transcript, or kept a better take. Ignore only the superseded suggestions.
function directionTarget(line) {
  const fields = () => JSON.stringify([line.label, line.words, line.sheet, ttsBody(line)]);
  const before = fields(), take = line.res;
  return current => current === line && line.res === take && !line.busy && !composingWords.has(line) && fields() === before;
}
function applyDirection(l, x) {  // a line's direction from /api/direct; false when there is none for it
  if (!x || !(x.delivery_id || x.mood || typeof x.words === "string")) return false;
  l.sheet = x.sheet; l.res = null; l.dhow = x.reason || ""; delete l.manner;
  l.mood2 = null; l.mix = null; l.mstr = null;
  if (typeof x.words === "string") { l.words = x.words; l.sound = x.sound && x.sound !== "none" ? x.sound : ""; l.delivery_id = null; l.delivery_text = null; l.mood = "auto"; return true; }  // VoxCPM2: the words go to the model with the line
  if (!x.delivery_id && x.mood) {
    Object.assign(l, {mood: x.mood, mood2: x.mood2 || null, mix: x.mood_mix ?? 0, mstr: x.mood_strength ?? null,
      words: null, delivery_id: null, delivery_text: null, sound: x.sound && x.sound !== "none" ? x.sound : ""});
    return true;
  }
  l.delivery_id = x.delivery_id; l.delivery_text = x.delivery_text;
  return true;
}
async function directAll() {
  // Stop: the server makes no further LLM request and returns the lines of the current passage it had decided; those and
  // every earlier passage stay directed
  if (BUSY === "generate") return genAll();  // generating is running: this press stops it
  if (BUSY) { STOP = true; setTool($("direct"), t("Stopping…"), "stop"); api("/api/direct/cancel", {}).catch(() => {}); return; }
  const L = lines(); if (!L.length) return;
  const targets = L.map(directionTarget);
  BUSY = "direct"; STOP = false; setTool($("direct"), t("Stop"), "stop");
  try { await syncModel(); } catch (e) {}
  const all = L.map(l => ({label: l.label || l.voice, voice: l.voice, text: l.text, words: l.words || ""})), CH = 8, t0 = Date.now();
  let done = 0, clips = 0;
  const speech = INFO.speech;
  const here = () => L === lines() && targets.length === L.length && abChapterShown() && INFO.speech === speech;
  try {
    if (!directMode()) return toast(DIRECT_HELP()[""], 5000);
    for (let c = 0; c < L.length && !STOP; c += CH) {  // one passage at a time, each with the lines around it as context
      if (!here()) return;
      const el = (Date.now() - t0) / 1000, eta = c ? Math.round(el / c * (L.length - c)) : null;
      setProgress(c, L.length, eta == null ? null : (eta > 90 ? t("{n} min", {n: Math.round(eta / 60)}) : t("{n} s", {n: eta})), t("Directing"));
      if (!c) $("progtxt").textContent = !INFO.llm ? t("Loading the LLM (first time ~1 min)…") : STORY.get(L) ? t("Directing lines 1–{k} of {n}", {k: Math.min(CH, L.length), n: L.length}) : t("Reading the chapter, then directing…");
      const nums = []; for (let n = c + 1; n <= Math.min(c + CH, L.length); n++) nums.push(n);
      const r = await api("/api/direct", {lines: all, nums, mode: directMode(), ...bookContext()});
      if (!here()) return;
      INFO.llm = true; if (r.story) STORY.set(L, r.story);
      for (const [n, x] of Object.entries(r.sheets)) {
        const l = L[n - 1];
        if (targets[n - 1](l) && applyDirection(l, x)) { done++; if (x.delivery_id) clips++; }
        all[n - 1].words = l.words || "";  // the next passages see them
      }
      render();
    }
    toast(STOP ? tn(done, "Stopped: the 1 line directed so far keeps its direction", "Stopped: the {n} lines directed so far keep their direction")
      : directMode() === "words" ? tn(done, "Directed 1 line: a line gets the director's words where the scene calls for them; edit them in the inspector", "Directed {n} lines: a line gets the director's words where the scene calls for them; edit them in the inspector")
      : directMode() === "mood" ? tn(done, "Directed 1 line by mood; change it in the inspector", "Directed {n} lines by mood; change them in the inspector")
      : clips === done ? tn(done, "Directed 1 line: each copies the delivery of one of the voice's real clips", "Directed {n} lines: each copies the delivery of one of the voice's real clips")
      : tn(done, "Directed 1 line: {k} copy the delivery of one of the voice's real clips", "Directed {n} lines: {k} copy the delivery of one of the voice's real clips", {k: clips}), 5000);
  } catch (e) { toast(t("Directing failed: {err}", {err: e.message}), 5000); }
  finally { setProgress(0, 0); BUSY = false; setTool($("direct"), t("Direct"), "sparkles"); }
}
let PLAYALL = false, PLAYALL_PAUSED = false, PLAYALL_WAKE = null, PLAYALL_LOOP = 0;
const playAllLabel = () => PLAYALL ? (PLAYALL_PAUSED ? [t("Resume"), "play"] : [t("Pause"), "pause"]) : [t("Play All"), "play"];
function wakePlayAll() { const w = PLAYALL_WAKE; PLAYALL_WAKE = null; if (w) w(); }
function stopPlayAll() {  // Esc: the end of Play All, also between two lines or while paused
  if (!PLAYALL) return;
  PLAYALL = false; PLAYALL_PAUSED = false; PLAYER.pause(); wakePlayAll(); markPlaying();
}
function pausePlayAll() {  // the line stops where it is; Resume (or the line's own play button, or Space) goes on from there
  PLAYALL_PAUSED = true; const p = PLAYER;
  if (!p.paused) p.pause(); else wakePlayAll();  // between lines: cut the gap short, then wait for Resume
  markPlaying();
}
function resumePlayAll() {
  PLAYALL_PAUSED = false; const p = PLAYER;
  if (p.src && !p.ended && p.currentTime > 0 && p.paused && PLAY_I != null) p.play();  // in the middle of a line: from there
  else wakePlayAll();  // between lines: the next one
  markPlaying();
}
function followRow(i) {  // Play All: the playing line stays on screen (brought to the middle once it has gone off it)
  const row = $("ln" + i); if (!row) return;
  let box = row.parentElement;  // the element that scrolls the lines
  while (box && box !== document.body && !(/(auto|scroll)/.test(getComputedStyle(box).overflowY) && box.scrollHeight > box.clientHeight)) box = box.parentElement;
  const r = row.getBoundingClientRect(), b = box && box !== document.body ? box.getBoundingClientRect() : {top: 0, bottom: innerHeight};
  if (r.top < b.top + 8 || r.bottom > b.bottom - 8)
    row.scrollIntoView({block: "center", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth"});
}
const AHEAD = 2;  // Play All generates up to this many lines beyond the one playing: one at a time until it is that far
// ahead (the first line sounds as soon as it can), then the lines after them Batch at a time (Drama 3), each batch started
// as soon as the made lines still to play after the one playing are down to AHEAD
async function playAll() {
  const p = PLAYER; p.wake();
  if (PLAYALL) return PLAYALL_PAUSED ? resumePlayAll() : pausePlayAll();
  PLAYALL = true; PLAYALL_PAUSED = false; markPlaying();
  const L = lines(), ready = [], made = [], sleep = ms => new Promise(res => setTimeout(res, ms));
  const wait = ms => new Promise(res => { PLAYALL_WAKE = res; if (ms != null) setTimeout(res, ms); });
  // from the selected line to the end. The last line selected (where the last Play All ended) means from the top.
  const from = AB.cue && (AB.cue.i === SEL[MODE] || abClipSel()) ? AB.cue.i
    : SEL[MODE] > 0 && SEL[MODE] < L.length - 1 ? SEL[MODE] : 0;
  const cue = abCueOf(from);  // the strip's playhead placed inside that line: it starts from there
  let at = from;  // the line playing (or waited for)
  let due = 0;  // when the next line is to start on the audio clock: the end of the last one and the pause
  (async () => {  // generation runs ahead of playback, so the next line is ready when this one ends
    for (let k = from, n; k < L.length && PLAYALL; k += n) {
      const batch = batchSize() > 1 && k - from > AHEAD;  // AHEAD lines beyond the first are made: the next ones in batches
      while (PLAYALL && k > at + AHEAD + (batch ? 1 : 0)) await sleep(200);  // a batch starts while AHEAD made lines are still to play
      if (!PLAYALL) break;
      n = batch ? Math.min(batchSize(), L.length - k) : 1;
      const group = [...Array(n).keys()].map(j => k + j), got = genGroup(group);
      group.forEach((i, j) => { ready[i] = got[j]; });
      const res = await Promise.all(got);
      group.forEach((i, j) => { made[i] = res[j]; });
    }
  })();
  PLAYALL_LOOP++;  // the strip waits for this loop to end before it starts Play All again from another line
  try {
    lines: for (let i = from; i < L.length && PLAYALL; i++) {
      at = i;
      while (!ready[i] && PLAYALL) await sleep(50);
      if (!PLAYALL) break;
      const r = await ready[i]; if (!r) continue;
      while (PLAYALL && PLAYALL_PAUSED) await wait();  // paused between lines: wait for Resume
      if (!PLAYALL) break;
      select(i, false, "playhead"); followRow(i);  // draw just before the line sounds, leaving time for the inspector
      const layout = await lineLevels(Math.max(i === from ? 1000 : 50, (due - pjCtx().currentTime) * 1000 - 30));
      const db = lineDb(layout, i), pan = linePan(layout, i);
      if (!PLAYALL) break;
      while (PLAYALL && PLAYALL_PAUSED) await wait();
      if (!PLAYALL) break;
      await playUrl(r.url, i, i === from ? cue : undefined, {when: due, db, pan});  // it starts on the sample the pause ends on
      if (made[i + 1] && made[i + 1].url) lineBuffer(made[i + 1].url);  // the next line is decoded while this one plays
      const url = p.dataset.url;
      for (;;) {  // until the line ends; a pause (Pause, Space, the line's own button) waits for it to play on
        const how = await new Promise(res => { p.onended = () => res("end"); PLAYALL_WAKE = () => res("stop");
          p.onpause = () => { if (!p.ended && p.currentTime < p.duration - 0.05) res("pause"); }; });
        if (how !== "pause" || !PLAYALL) break;
        PLAYALL_PAUSED = true; markPlaying();
        await new Promise(res => { p.onplay = res; PLAYALL_WAKE = res; });
        p.onplay = null;
        if (!PLAYALL || p.dataset.url !== url) break lines;  // stopped, or another line or clip was played instead
        PLAYALL_PAUSED = false; markPlaying();
        if (p.paused) await new Promise(res => setTimeout(res, 50));  // play() was asked for: let it start
      }
      if (!PLAYALL || p.dataset.url !== url) break;
      const nx = lines()[i + 1];  // pause between lines (lines end without silence): longer when the voice changes
      if (nx && !PLAYALL_PAUSED) {
        due = p.endsAt + (nx.voice === lines()[i].voice ? INFO.gap_same : INFO.gap_change);  // on the audio clock, from the line's last sample
        if (made[i + 1] && made[i + 1].url) lineBuffer(made[i + 1].url);
        await wait(Math.max(0, (due - pjCtx().currentTime) * 1000 - 150));  // the next line is selected and drawn, then waits for the clock
      }
      PLAYALL_WAKE = null;
    }
  } finally { p.onended = p.onpause = p.onplay = null; PLAYALL = false; PLAYALL_PAUSED = false; PLAYALL_WAKE = null; PLAYALL_LOOP--; markPlaying(); }
}
// Never infer a delivery from the audition. A chapter without a backing take
// keeps one-click export, even if its companion project already has empty tracks.
async function chapterMixChoice(ch) {
  let backing = abHasMix();
  if (!abPj()) {  // the strip may be collapsed, or still reading this chapter
    try {
      const layout = await pjApi("GET", abUrl(ch, "/timeline"));
      backing = !!layout.extras?.clips || chapterStereo(layout);
    }
    catch { backing = true; }  // unknown: offer both choices
  }
  const dialog = $("chapter-mix");
  if (ch !== abBook() || !abChapterShown() || dialog.open) return null;
  if (!backing) return "current";
  dialog.returnValue = "";
  const choice = new Promise(resolve => dialog.addEventListener("close", () => resolve(dialog.returnValue), {once: true}));
  dialog.showModal();
  const mix = await choice;
  return (mix === "current" || mix === "narration") && ch === abBook() && abChapterShown() ? mix : null;
}
async function exportMp3() {
  if (MODE === "book") return bookExport();
  const L = lines();
  if (!L.length) return;
  if (L.some(l => !l.res)) { toast(t("Generating the remaining lines first…")); await genAll(); }
  if (L.some(l => !l.res)) return toast(t("Some lines failed; fix them and export again"), 4000);
  const title = MODE === "sample" ? t("Sample chapter") : (L[0].text || "").replace(/\s+/g, " ").trim().slice(0, 24);  // kept under this title (Exports)
  if (abBook()) {  // Your own chapter: the chapter export (its tracks mixed in, the licence check, tags), kept in Exports under the title
    const ch = abBook();
    if (!(await flushChapter(ch))) return;
    const mix = await chapterMixChoice(ch);
    if (!mix || !(await flushChapter(ch))) return;
    let r; try { r = await pjApi("POST", abUrl(ch, "/export"), {title, mix}); }
    catch (e) {
      if (e.status === 409 && e.body && e.body.report && abPj()) openLicence({detail: e.body.detail, report: e.body.report});
      else toast(t("Export failed: {err}", {err: e.message}), 5000);
      return;
    }
    if (mix === "narration" && r.mix !== mix) return toast(t("This version cannot export narration separately."), 5000);
    const a = document.createElement("a"); a.href = r.url; a.download = r.name; document.body.appendChild(a); a.click(); a.remove();
    return loadExports();
  }
  const r = await api("/api/export", {paths: L.map(l => l.res.path), voices: L.map(l => l.voice), asked: L.map(l => (l.volume || 0) + (l.gain || 0)), title, kind: "chapter"});
  const a = document.createElement("a"); a.href = r.url; a.download = r.name; document.body.appendChild(a); a.click(); a.remove();
  loadExports();
}
