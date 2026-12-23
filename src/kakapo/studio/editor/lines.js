// ---- the line list: each row is built once and its parts are updated in place, so editing a line keeps the caret
const refLabel = l => l.support_ref_id ? t("two clips") : l.res?.ref_id ? `${esc(ml(l.res.ref_mood || ""))}${l.res.mood_by_model ? " + " + esc(t("{mood} by the model", {mood: ml(l.res.mood_by_model)})) : ""} · ${esc(String(l.res.ref_id).slice(-9))}` : (l.ref_id ? t("chosen") : t("auto"));
const isW = s => !!(s && typeof s.words === "string");  // a line directed in mode "words" (VoxCPM2): its sheet holds the words ("" for none)
// the direction that applies with the speech model in use: VoxCPM2 takes only the director's words; IndexTTS everything else
// (a line directed for the other model keeps its sheet, which comes back when that model is chosen again; a line directed
// in the retired mode "Manner 2" has a sheet with a manner and is spoken plainly)
const dsheet = l => !l.sheet || (l.sheet.manner && !isW(l.sheet)) ? null : vox() === isW(l.sheet) ? l.sheet : null;
// what VoxCPM2 was told for a generated line (the server's `composed`)
// what the speech model in use takes, as its plugin's manifest says (the server's INFO.facts; never decided by its name)
const fact = k => !!(INFO && INFO.facts && INFO.facts[k]);
const vox = () => fact("words");  // directed in words (VoxCPM2 in brackets, Drama 3 as a style prefix): the Words box, the director's words
// a sentence the model's manifest gives for a control ([op.notes]), in the page's language; <b> is the one markup kept
const modelNote = k => { const n = INFO && INFO.facts && INFO.facts.notes && INFO.facts.notes[k]; return n ? n[LANG] || n.en || "" : ""; };
const rich = s => esc(s).replace(/&lt;(\/?)b&gt;/g, "<$1b>");
const voxName = () => (INFO && INFO.engine) || "";  // the speech model's name, as the server gives it (its manifest's)
const can = k => !INFO || !INFO.controls || INFO.controls[k] !== false;
const plainSheet = s => isW(s) ? !s.words : s.mood === "neutral" && !sheetTwo(s) && s.rate === "normal" && s.f0 === "normal" && s.loud === "normal";  // the voice's usual delivery: no tag on the line
const sheetTwo = s => !!(s.mood2 && s.mood2 !== "neutral" && s.mood2 !== s.mood && s.mix && s.mix !== "none");  // a second mood mixed in
function sheetMood(s) {  // a sheet's mood in words: "sad", "sad with some fearful", "sad + fearful" (as director.moods_of)
  if (!sheetTwo(s)) return ml(s.mood);
  return s.mix === "half" ? `${ml(s.mood)} + ${ml(s.mood2)}` : t("{mood} with some {mood2}", {mood: ml(s.mood), mood2: ml(s.mood2)});  // "neutral with some surprised": a tinge
}
const fmtPitch = v => v == null ? t("Auto") : (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v) + "%";
const fmtVol = v => v == null ? t("Auto") : fmtDb(v);
const sheetPitch = s => s.pitch != null ? fmtPitch(s.pitch) : lv(s.f0);
const sheetVol = s => s.volume != null ? fmtDb(s.volume) : lv(s.loud);
const sheetText = s => isW(s) ? (s.words || t("usual")) : `${sheetMood(s)}${s.strength && (s.mood !== "neutral" || sheetTwo(s)) ? " (" + lv(s.strength) + ")" : ""} · ` + t("pace {rate} · pitch {pitch} · loud {loud}", {rate: lv(s.rate), pitch: sheetPitch(s), loud: sheetVol(s)})
  + (s.hold && s.hold !== "none" ? " · " + t("hold {hold}", {hold: lv(s.hold)}) : "");
function rowMeta(l, i) {
  const who = voiceName(l.voice), role = voiceNameFor(l.label) || who || t("no voice");
  return `<span class="pop" title="${esc(t("Voice") + (who ? " · " + who : ""))}"><span class="dot" style="background:${color(l.voice)}"></span><select data-act="voice" aria-label="${t("Voice of line {n}", {n: i + 1})}" aria-describedby="speaker${i}" onchange="setVoice(${i}, this.value, this)">${voiceOptions(l.voice)}</select><span class="script-speaker" id="speaker${i}">${esc(role)}</span></span>`
    + (l.label && !["NARRATOR", "OTHER"].includes(l.label) && l.label !== l.voice ? `<button class="tag" data-act="spk" title="${t("Character in the text. Click to choose one voice for all their lines.")}" onclick="openSpeakers(${q(l.label)})">${esc(t("as {name}", {name: l.label}))}</button>` : "")
    + rowEditTags(l, i)
    + (ownVoices().length && !l.support_ref_id  // a model of its own voices: the one this voice speaks in, chosen for all its lines (no clip is used)
      ? `<button class="tag" data-act="ref" onclick="openRefs(${q(l.voice)}, null)" title="${esc(t("The model's own voice {name} speaks in. Click to choose another for all of {name}'s lines (C).", {name: voiceName(l.voice)}))}">${ic("wave")}${esc(presetLabel((INFO.voices.find(v => v.name === l.voice) || {}).preset || ""))}</button>`
      : `<button class="tag" data-act="ref" onclick="openRefs(${q(l.voice)}, ${i})" title="${t("Reference clip: the model copies its timbre, mood and pace. Click to choose (C).")}">${ic("wave")}${t("ref")} ${refLabel(l)}</button>`)
    + (perfTag(l) ? `<button class="tag" data-act="perf" title="${t("Speed and strength of this line (in the inspector)")}" onclick="select(${i}); if (!document.body.classList.contains('insp')) toggleInspector(); $('direct-line-tab')?.click()">${ic("gauge")}${esc(perfTag(l))}</button>` : "")
    + (dsheet(l) && !plainSheet(dsheet(l)) && !vox() ? `<span class="tag dir" title="${esc(ts(dsheet(l).why))}${l.delivery_text && !vox() ? " — " + esc(t("copies: {text}", {text: l.delivery_text})) : ""}">${ic("sparkles")}${esc(sheetText(dsheet(l)))}</span>` : "");
}
const secs = v => Number.isFinite(v) ? t("{n} s", {n: v.toFixed(1)}) : "—";
const rowStatus = l => l.busy ? `<span class="spin"></span>${l.editing ? t("editing…") : t("generating…")}`
  : !l.res && l.failed ? `<span class="bad" title="${esc(ts(l.failed))}">${ic("warn")}${t("failed")}</span>`
  : l.res && l.check && l.check.flag ? `<span class="chk" title="${esc(l.check.why === "extra" ? t("Speech recognition heard words that are not in the text: {heard}. Listen, and regenerate it if it says more than its text.", {heard: l.check.heard})
      : t("Speech recognition heard: {heard} ({pct}% different). Listen, and regenerate it if a word is wrong.", {heard: l.check.heard, pct: Math.round(100 * l.check.cer)}))}">${ic("warn")}${t("check")}</span> · ${secs(l.res.dur)}`
  : l.res ? `${secs(l.res.dur)}${l.res.edit ? ` · <span title="${esc(l.res.edit.label || "")}">${t("edited")}</span>` : l.res.cached ? "" : " · " + t("made in {s}", {s: secs(l.res.secs)})}`
  + (vox() ? (l.res.composed && l.res.composed.words ? ` · <span title="${esc(t("{model} was told: ({words})", {model: voxName(), words: l.res.composed.words}))}">${t("with words")}</span>`
    : l.res.continued ? ` · <span title="${esc(t("No words: {model} continued from the voice's own clip and its words, for the closest voice", {model: voxName()}))}">${t("from its clip")}</span>` : " · " + t("no words")) : "") : "";
const isPlaying = i => PLAY_I === i && !PLAYER.paused;
const rowNo = (l, i) => l.busy ? `<span class="spin"></span>` : isPlaying(i) ? ic("speaker") : String(i + 1);
const setHtml = (el, h) => {  // only when it changed; an image that is the same before and after is kept, not loaded and drawn again (a cover flashed on every line generated)
  if (!el || el._h === h) return false;
  const imgs = new Map([...el.querySelectorAll("img")].map(i => [i.outerHTML, i]));
  el._h = h; el.innerHTML = h;
  if (imgs.size) el.querySelectorAll("img").forEach(i => { const old = imgs.get(i.outerHTML); if (old) { i.replaceWith(old); imgs.delete(i.outerHTML); } });
  return true;
};
// Text input patches one row to preserve the caret. It still invalidates the
// same chapter state as a full redraw (timing, generation and persisted lines).
function linesChanged() {
  genAllTool(); abChanged();
  if (MODE === "own") saveOwn();
  if (MODE === "book") { renderBookHead(); bookSave(); }
}
function render() {
  linesChanged();
  const L = lines(), box = $("lines");
  if (!L.length) {
    studioUI.clearActions();
    box.dataset.mode = ""; box.dataset.n = "0";
    box.innerHTML = !INFO.voices.length ? emptyState("person", t("This voice bank is empty"),
        starterCan() ? t("Make three starter voices to begin with, record yourself reading for half a minute, or add recordings you have. Or load a bank that was saved to a file.")
          : t("Record yourself reading for half a minute, or add recordings you have. Or load a bank that was saved to a file."),
        (starterCan() ? `<button class="btn primary" onclick="starterVoices()">${ic("sparkles")}${t("Make Starter Voices…")}</button>` : "")
        + `<button class="btn${starterCan() ? "" : " primary"}" onclick="openAdd('record')">${ic("mic")}${t("Record a Voice…")}</button><button class="btn" onclick="openAdd('files')">${t("Add from Files…")}</button><button class="btn" onclick="$('bank-file').click()">${t("Load Bank File…")}</button>`)
      : MODE === "own" ? emptyState("doc", t("No lines yet"), t("Paste a chapter above and press Split into Lines. Dialogue in quotes is given to the characters."))
      : MODE === "book" ? emptyState("book", t("This chapter is not split yet"), t("Split into Lines finds the narration and the dialogue, and who says each line. Characters met in earlier chapters keep their voices."),
          `<button class="btn primary" onclick="bookSplit()">${t("Split into Lines")}</button>`)
      : emptyState("book", t("No sample available yet"), "");
    renderInspector(); $("speakersbtn").disabled = true; return;
  }
  $("speakersbtn").disabled = false;
  if (box.dataset.mode !== MODE || +box.dataset.n !== L.length) {
    if (edIsOpen() && ED) edHide();
    studioUI.clearActions();
    box.dataset.mode = MODE; box.dataset.n = L.length;
    box.innerHTML = L.map((l, i) => `<li class="ln" id="ln${i}" data-i="${i}" tabindex="-1" aria-describedby="speaker${i}">
      <span class="no num" id="no${i}"></span>
      <div class="meta" id="meta${i}"></div>
      <div class="acts"><span class="stat" id="st${i}"></span><span class="acts" id="acts${i}"></span></div>
      <div class="wds" hidden><span aria-hidden="true">(</span><input data-act="words" spellcheck="false" onfocus="bindWords(this, ${i})" oninput="fitWords(this)" onkeydown="if (event.key === 'Enter' && !event.isComposing) this.blur()"><span aria-hidden="true">)</span>
        <select data-act="sound" onchange="setSound(${i}, this.value)"></select></div>
      <div class="txt" contenteditable="true" spellcheck="false" role="textbox" aria-multiline="true"></div>
      <span class="bar pb" id="pb${i}"><i></i></span></li>`).join("");
    L.forEach((l, i) => rowLabels(i));
    revealRows(box);
  }
  L.forEach((l, i) => updateRow(i));
  markSelected(); renderInspector(); if ($("spksheet").open) renderSpeakers();
}
// a browser without field-sizing sizes the box by `size`: as wide as its words (a Chinese character takes two columns)
function fitWords(el) { el.size = Math.max(2, [...(el.value || el.placeholder || "")].reduce((n, c) => n + (c.codePointAt(0) > 0x2e7f ? 2 : 1), 0)); }
function rowLabels(i) {  // the row's own labels (built once; again when the language changes)
  const row = $("ln" + i); if (!row) return;
  row.setAttribute("aria-label", t("Line {n}", {n: i + 1}));
  const w = row.querySelector('[data-act="words"]');
  w.setAttribute("aria-label", t("Words for {model}, line {n}", {model: voxName(), n: i + 1})); w.placeholder = t("words for {model}: none", {model: voxName()});
  w.title = t("How the line is said: feeling, then loudness, pitch or pace (e.g. firm, assured tone, a little faster). Accent, age and timbre come from the voice's clip.");
  const s = row.querySelector('[data-act="sound"]'); s.setAttribute("aria-label", t("Sound before line {n}", {n: i + 1})); s.title = t("A sound before the line, such as a sigh or a laugh");
  row.querySelector(".txt").setAttribute("aria-label", t("Text of line {n}", {n: i + 1}));
}
function updateRow(i) {
  studioUI.refresh("chapter");
  const l = lines()[i], row = $("ln" + i); if (!l || !row) return;
  const f = document.activeElement, act = row.contains(f) ? f.dataset.act : null;
  setHtml($("no" + i), rowNo(l, i));
  const changed = setHtml($("meta" + i), rowMeta(l, i));
  studioUI.lineActions($("acts" + i), i);
  const take = l.res ? l.res.url || l.res.path || "1" : "";
  if (row.dataset.res !== undefined && take && row.dataset.res !== take) popIn(row.querySelector('[data-act="play"]'));  // new audio just arrived
  row.dataset.res = take;
  setHtml($("st" + i), rowStatus(l));
  const t = row.querySelector(".txt");
  // the text box follows the line's text (an edit can change its words), except while you are typing a change into it
  if (t.innerText !== l.text && (t !== document.activeElement || t.innerText === t.dataset.shown)) t.textContent = l.text;
  t.dataset.shown = l.text;
  paintEdits();
  const w = row.querySelector(".wds"), wi = w.querySelector("input");  // VoxCPM2: the words it is given before the line, as it reads them: "(words)text"
  w.hidden = !vox();
  if (wi !== document.activeElement && wi.value !== (l.words || "")) wi.value = l.words || "";
  fitWords(wi);
  w.classList.toggle("on", !!l.words);
  const ws = w.querySelector("select"), opts = soundOptions(l.sound);  // the model's own sounds (Drama 3: its tags)
  if (ws.dataset.o !== opts) { ws.innerHTML = opts; ws.dataset.o = opts; }
  ws.classList.toggle("on", !!l.sound && l.sound !== "none");
  row.classList.toggle("busy", !!l.busy); row.classList.toggle("failed", !l.res && !!l.failed); row.classList.toggle("playing", isPlaying(i)); row.style.setProperty("--vc", color(l.voice));
  if (changed && act && !row.contains(document.activeElement)) row.querySelector(`[data-act="${act}"]`)?.focus({preventScroll: true});  // keep the keyboard where it was
}
function rowEditTags(l, i) {
  const e = l.res && l.res.edit; if (!e) return "";
  const ops = e.uops || e.ops || [], src = chars(e.fromText || "");
  const say = o => o.kind === "emotion" ? (o.desc ? `“${o.desc}”` : `${EMO_LABEL()[o.type] || o.type}${o.level && o.level !== 2 ? " · " + ELEVEL()[o.level - 1] : ""}`)
    : o.kind === "pitch" ? t("{n} st", {n: (o.semitones > 0 ? "+" : "−") + Math.abs(o.semitones)}) : o.kind === "rate" ? `${o.factor}×`
    : o.kind === "replace" ? `→ “${o.text}”${sayOf(o) ? " · " + emoSay(sayOf(o)) : ""}` : o.kind === "insert" ? `+ “${o.text}”${sayOf(o) ? " · " + emoSay(sayOf(o)) : ""}` : o.kind === "delete" ? `− “${src.slice(o.start, o.end).join("")}”`
    : o.act === "red" ? t("shorter pause") : t("pause");
  const all = [...ops.map(o => ({k: o.kind, t: say(o)})), ...(e.uenhance ? [{k: "enhance", t: t("cleaned up")}] : [])];
  const shown = all.slice(0, 4);
  return shown.map(x => `<button class="tag etag k-${x.k}" data-act="etag" onclick="openEdit(${i})" title="${esc(t("Edited: {label}. Click to change the edits", {label: e.label || ""}))}">
      <i class="dot"></i>${esc(x.t)}</button>`).join("") + (all.length > 4 ? `<button class="tag etag" onclick="openEdit(${i})">+${all.length - 4}</button>` : "");
}
function editMarks(l) {  // [{kind, a, b}] in the line's text (UTF-16) for the edits that made its take: the edited words, the new words
  const e = l.res && l.res.edit; if (!e || !e.ops || e.fromText == null) return [];
  const src = chars(e.fromText), u16 = cp => src.slice(0, cp).join("").length, T = l.text, out = [];
  const textOps = e.ops.filter(o => ["replace", "insert", "delete"].includes(o.kind));
  const shift = cp => textOps.reduce((d, o) => o.end <= cp && (o.kind !== "insert" || o.start < cp) ? d + (o.kind === "delete" ? 0 : (o.text || "").length) - (u16(o.end) - u16(o.start)) : d, 0);
  for (const o of e.uops || e.ops) {
    if (o.kind === "pause" || o.kind === "delete") continue;
    const isNew = o.kind === "replace" || o.kind === "insert", words = isNew ? o.text : src.slice(o.start, o.end).join("");
    if (!words || !words.trim()) continue;
    const want = u16(o.start) + shift(o.start);
    let best = -1;  // the occurrence of these words nearest where they should be
    for (let k = T.indexOf(words); k >= 0; k = T.indexOf(words, k + 1)) if (best < 0 || Math.abs(k - want) < Math.abs(best - want)) best = k;
    if (best >= 0 && Math.abs(best - want) <= 2) out.push({kind: o.kind, a: best, b: best + words.length});
    else if (!isNew) {  // words changed inside it: by position, through the changes before its end
      const a = Math.max(0, want), b = Math.min(T.length, u16(o.end) + shift(o.end));
      if (b > a) out.push({kind: o.kind, a, b});
    }
  }
  return out;
}
let PAINT = 0;
function paintEdits() {  // CSS custom highlights: coloured underlines on the edited lines, without changing their text boxes
  if (!window.CSS || !CSS.highlights || PAINT) return;
  PAINT = requestAnimationFrame(() => {
    PAINT = 0;
    const H = {};
    lines().forEach((l, i) => {
      const m = editMarks(l); if (!m.length) return;
      const t = $("ln" + i)?.querySelector(".txt"), node = t && t.firstChild;
      if (!node || node.nodeType !== 3 || node.data !== l.text) return;
      m.forEach(x => { const r = new Range(); r.setStart(node, x.a); r.setEnd(node, Math.min(x.b, node.data.length)); (H[x.kind] ||= new Highlight()).add(r); });
    });
    ["emotion", "pitch", "rate", "replace", "insert"].forEach(k => CSS.highlights.set("ed-" + k, H[k] || new Highlight()));
  });
}
function emptyState(icon, title, text, buttons = "") {
  return `<li class="empty">${ic(icon)}<h3>${esc(title)}</h3>${text ? `<p>${esc(text)}</p>` : ""}${buttons ? `<div class="row">${buttons}</div>` : ""}</li>`;
}
// ---- selection: a click on a row, or ↑/↓; the inspector shows the selected line
// Loading a chapter and following playback also highlight a row. Only a
// deliberate selection should narrow an assistant request to that line.
let chosenLine;
function lineChosen() { return !!chosenLine && chosenLine === lines()[SEL[MODE]]; }
function select(i, focus, source = "selection") {
  const L = lines(); if (!L.length) return;
  SEL[MODE] = Math.max(0, Math.min(L.length - 1, i));
  chosenLine = source === "selection" ? L[SEL[MODE]] : undefined;
  abLineSelected(); markSelected(); renderInspector();
  window.dispatchEvent(new Event("studio:selection"));
  if (source === "selection") window.dispatchEvent(new Event("studio:pick"));
  const row = $("ln" + SEL[MODE]);
  if (focus && row) { row.focus({preventScroll: true}); row.scrollIntoView({block: "nearest", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth"}); }
}
function markSelected() {
  studioUI.refresh("selection");
  const s = Math.min(SEL[MODE], lines().length - 1); SEL[MODE] = Math.max(0, s);
  document.querySelectorAll(".ln").forEach(r => { const on = +r.dataset.i === SEL[MODE]; r.classList.toggle("sel", on); r.tabIndex = on ? 0 : -1; r.setAttribute("aria-selected", on); });
}
$("lines").addEventListener("pointerdown", e => { const r = e.target.closest(".ln"); if (r) select(+r.dataset.i); });
$("lines").addEventListener("focusin", e => { const r = e.target.closest(".ln"); if (r && +r.dataset.i !== SEL[MODE]) select(+r.dataset.i); });
$("lines").addEventListener("input", e => { if (e.target.classList.contains("txt")) editText(+e.target.closest(".ln").dataset.i, e.target.innerText); });

const REFPICK = new WeakMap();  // the reference clip shown for a generated line, when the model heard several
function pickRef(i, k) { const r = lines()[i] && lines()[i].res; if (r) { REFPICK.set(r, k); renderInspector(); } }
const clipLabel = text => [...(text || "")].length > 24 ? [...text].slice(0, 24).join("") + "…" : text || "";
function renderInspector() {
  if (document.body.classList.contains("projmode")) return pjInspector();  // a project's clip (Projects, below)
  if (abClipSel()) return pjInspector();  // a clip on the chapter's own Music or Sounds track, in its strip
  const L = lines(), i = SEL[MODE], l = L[i], box = $("insp");
  const open = document.body.classList.contains("insp");
  // Panes are first measured before the Vue module starts. Keep the clip and sample
  // inspectors intact, and release auditions as soon as the selected chapter leaves.
  if (INFO) studioUI.views.lineInspector(open && l && abBook() ? inspectorLine(abBook(), i, l) : null);
  if (!open) return;
  // A pending generation or review may repaint this same line mid-keystroke.
  // Replacing the focused textarea would discard its caret and IME session.
  if (l && document.activeElement?._wordLine === l && box.contains(document.activeElement)) return;
  if (!l) { $("insptitle").textContent = t("Inspector"); $("inspsub").textContent = ""; box.innerHTML = `<div class="noselect">${t("No Selection")}</div>`; box._h = null; return; }
  $("insptitle").textContent = t("Line {n}", {n: i + 1}); $("inspsub").textContent = t("of {n}", {n: L.length});
  const r = l.res, s = dsheet(l);
  const refs = r ? [{id: r.ref_id, text: r.ref_text, mood: r.ref_mood, url: r.ref_url}, ...(r.more_refs || [])] : [];
  const k = Math.min(REFPICK.get(r) || 0, Math.max(refs.length - 1, 0)), c = refs[k];
  const alias = l.label && l.label !== l.voice && !["NARRATOR", "OTHER"].includes(l.label);
  const casting = `<div class="isec"><h3>${t("Voice")}</h3>
      ${!abBook() || alias ? `<div class="who">${avatar(l.voice)}<span class="vmeta"><span class="vn">${esc(voiceName(l.voice) || t("no voice"))}</span>${alias ? `<span class="vs">${esc(t("as {name} in the text", {name: l.label}))}</span>` : ""}</span></div>` : ""}
      <div class="kv"><span>${t("Voice")}</span><select class="field" aria-label="${t("Voice")}" onchange="setVoice(${i}, this.value, this)">${voiceOptions(l.voice)}</select>
        <span>${t("Mood")}</span><select class="field" aria-label="${t("Mood")}" title="${moodTitle(l)}" onchange="setMood(${i}, this.value)">${moodOptions(l.mood || "auto", dsheet(l))}</select>
        ${fact("mix") ? `<span>${t("Mixed with")}</span><select class="field" aria-label="${t("Second mood, mixed with the first")}" title="${mixTitle(l)}" onchange="setMood2(${i}, this.value)" ${canMix(l) ? "" : "disabled"}>${mood2Options(l)}</select>` : ""}</div>
      ${moodHint(l)}${speakerHint(l)}</div>
    <div class="isec"><h3>${t("Reference Clip")}</h3>
      ${c?.url ? `${refs.length > 1 ? `<select class="field" aria-label="${t("Reference Clip")}" onchange="pickRef(${i}, +this.value)">${refs.map((m, j) => `<option value="${j}" ${j === k ? "selected" : ""}>${j + 1}. ${esc(clipLabel(m.text))}</option>`).join("")}</select>` : ""}
        <div class="quote"><span class="mood">${esc(ml(c.mood || "neutral"))}</span>${esc(c.text || "")}</div>
        <div class="inline"><button class="btn" data-src="${esc(c.url)}" onclick="playUrl(${q(c.url)})">${ic("play")}${t("Play Clip")}</button><span class="small">${esc((c.id || "").slice(-9))}${!k && r.mood_by_model ? " · + " + esc(t("{mood} by the model", {mood: ml(r.mood_by_model)})) : ""}</span></div>`
        : `<div class="small">${l.ref_id ? t("Chosen by hand; shown when the line is generated.") : DEFAULT_REF[l.voice] ? t("The voice's default clip.") : t("Chosen automatically when the line is generated.")}</div>`}
      <div class="inline"><button class="btn" onclick="openRefs(${q(l.voice)}, ${i})">${t("Choose Clip…")}</button>
        ${INFO?.can_audition && c?.id && c.url ? `<button class="btn" id="audition-voice">${ic("ear")}${t("Audition voice")}</button>` : ""}</div></div>`;
  const direction = `<div class="isec"><h3>${t("Direction")}</h3>
      ${abBook() ? `<p class="line-quote">${esc(l.text)}</p>` : ""}
      ${vox() ? wordsBox(l, i) : ""}
      ${isW(s) ? (s.why ? `<div class="small" style="line-height:1.5">${esc(ts(s.why))}</div>` : "") : s ? `<div class="kv"><span>${t("Mood")}</span><span>${esc(sheetMood(s))}${s.strength && (s.mood !== "neutral" || sheetTwo(s)) ? " · " + esc(lv(s.strength)) : ""}</span><span>${t("Pace")}</span><span class="num">${esc(lv(s.rate))}</span><span>${t("Pitch")}</span><span class="num">${esc(sheetPitch(s))}</span><span>${t("Loudness")}</span><span class="num">${esc(sheetVol(s))}</span></div>
        ${s.why ? `<div class="small" style="line-height:1.5">${esc(ts(s.why))}</div>` : ""}
        ${l.delivery_text ? `<div class="small">${t("Copies the delivery of")}</div><div class="quote">${esc(l.delivery_text)}</div>`
          : `<div class="small" style="line-height:1.45">${t("This voice has no clip to copy this delivery from, so the line is spoken in the voice's own way.")}</div>`}
        ${r && r.delivery_url ? `<div><button class="btn" data-src="${esc(r.delivery_url)}" onclick="playUrl(${q(r.delivery_url)})">${ic("play")}${t("Play Delivery Clip")}</button></div>` : ""}`
        : vox() ? ""  // VoxCPM2: the Words box above is the whole direction
        : `<div class="small" style="line-height:1.45">${t("Not directed. The director reads the story around the line, decides its mood, pace, pitch and loudness, then picks one of the voice's real clips delivered that way to copy (Direction in Models).")}</div>`}
      ${storyBox()}
      <div class="inline"><button class="btn primary" onclick="directLine(${i})" ${l.busy || l.directing ? "disabled" : ""}>${l.directing ? `<span class="spin"></span>${t("Directing…")}` : ic("sparkles") + (s ? t("Direct Again") : t("Direct This Line"))}</button>
        ${MODE === "book" && r && !l.busy ? `<button class="btn" onclick="listenDecision(${i},'notes')">${t("Direction notes")}</button>` : ""}</div></div>`;
  const h = `${abBook() ? direction + casting : casting + direction}
    ${perfSection(l, i)}
    <div class="isec"><h3>${t("Audio")}</h3>
      ${r && abBook() && !l.busy ? `<div class="inline">
        <button class="btn" onclick="listenDecision(${i},'review')">${t("Review take")}</button>
        ${MODE === "book" ? `<button class="btn" onclick="listenDecision(${i},'compare')">${t("Compare takes")}</button>` : ""}</div>` : ""}
      ${r && r.reached ? reachedText(r.reached) : ""}
      ${r && r.composed && r.composed.words ? `<div class="small" style="line-height:1.45">${esc(t("{model} was told “{words}”.", {model: voxName(), words: r.composed.words}))}</div>` : ""}
      ${r && r.edit ? `<div class="small" style="line-height:1.45">${esc(t("Edited (take {k} of {n}): {label}. Edit… lists the takes; any of them can go back in the chapter.", {k: edTakes(l).indexOf(edTakes(l).find(x => sameRes(x.res, r))) + 1, n: edTakes(l).length, label: r.edit.label || ""}))}</div>` : ""}
      ${r ? `<div class="kv"><span>${t("Length")}</span><span class="num">${secs(r.dur)}</span><span>${t("Made")}</span><span class="num">${r.cached ? t("from the cache") : Number.isFinite(r.secs) ? t("in {s}", {s: secs(r.secs)}) : "—"}</span></div>` : `<div class="small">${l.busy ? t("Generating…") : t("Not generated yet.")}</div>`}
      <div class="inline">${l.busy ? `<button class="btn" onclick="cancelGen()">${ic("stop")}${t("Stop")}</button>` : `<button class="btn primary" onclick="play(${i})">${ic(isPlaying(i) ? "pause" : "play")}${isPlaying(i) ? t("Pause") : t("Play")}</button><button class="btn" onclick="gen(${i}, true)">${ic("regen")}${t("Regenerate")}</button><button class="btn" onclick="openEdit(${i})" title="${t("Change how the line is said, or its words, without generating it again (E)")}" ${r ? "" : "disabled"}>${ic("wave")}${t("Edit…")}</button>`}</div>
      ${l.orig ? `<div><button class="btn" data-src="${esc(l.orig)}" onclick="playUrl(${q(l.orig)}, ${i})">${ic("ear")}${t("Original Recording")}</button></div>` : ""}</div>`;
  setHtml(box, h);
  const audition = $("audition-voice");
  if (audition) audition.onclick = () => auditionVoice(l.voice, i, c);
}

function stale(i) { const l = lines()[i]; l.res = null; }
function setVoice(i, v, el) {
  if (newVoice(v, el)) return addVoiceFor(speakerOf(lines()[i]), v);
  const L = lines(), lab = L[i].label, known = INFO.voices.some(x => x.name === lab);
  const idx = lab && !known && lab !== "NARRATOR" ? L.map((l, k) => l.label === lab ? k : -1).filter(k => k >= 0) : [i];
  idx.forEach(k => { L[k].voice = v; resetLineClips(L[k]); L[k].sheet = null; });  // recasting a character outside the cast recasts all their lines
  if (idx.length > 1) toast(t("{name}: {n} lines now use {voice}", {name: lab, n: idx.length, voice: voiceName(v)}));
  render();
}
