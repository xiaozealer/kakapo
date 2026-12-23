// ---- Edit Recording: a generated line changed by dots.tts.edit (speech_edit.py), each result a new take of the line.
// Positions are in Unicode code points (as the server counts them); the line's words are split with Intl.Segmenter.
const EK = () => ({emotion: t("Emotion"), pitch: t("Pitch"), rate: t("Speed"), replace: t("Replace"), delete: t("Delete"), insert: t("Insert"), pause: t("edit|Pause")});
const ESPAN = ["emotion", "pitch", "rate", "replace", "delete"], EPOINT = ["insert", "pause"];
const ELEVEL = () => [t("slight"), t("clear"), t("strong")], EPLEN = () => [t("short"), t("medium"), t("long")];
const sayOf = o => o.say || (o.emo ? {kind: "emotion", ...o.emo} : null);  // how a word edit's new words are said
const emoSay = e => !e ? "" : e.kind === "pitch" ? t("{n} st", {n: (e.semitones > 0 ? "+" : "−") + Math.abs(e.semitones)}) : e.kind === "rate" ? `${e.factor}×`
  : e.desc ? `“${e.desc}”` : `${(EMO_LABEL()[e.type] || e.type || "").toLowerCase()}${e.level && e.level !== 2 ? " · " + ELEVEL()[e.level - 1] : ""}`;
const EMO_LABEL = () => ({happy: t("Happy"), angry: t("Angry"), sad: t("Sad"), afraid: t("Afraid"), disgusted: t("Disgusted"), melancholic: t("Melancholic"), surprised: t("Surprised"), calm: t("Calm")});
const EQUAL = [[10, N_("Draft")], [20, N_("Good")], [32, N_("Best")]];  // steps of the model's sampler (the makers use 32)
let ED = null, EDINFO = null;
const edDefaults = () => ({num_steps: 32, guidance_scale: 1, speaker_scale: 1.5, use_xvector: true, ode_method: "euler", seed: EDINFO?.seed ?? 20260414});
function edLoadOpts() { try { return {...edDefaults(), ...JSON.parse(pref("edit.opts2") || "{}")}; } catch (e) { return edDefaults(); } }
const edSaveOpts = () => pref("edit.opts2", JSON.stringify(ED.opts));
const chars = s => Array.from(s);
function edTokens(text) {  // [{s, a, b, w (a word), sp (spaces)}] in code points
  let segs;
  try { segs = [...new Intl.Segmenter(/\p{Script=Han}/u.test(text) ? "zh" : "en", {granularity: "word"}).segment(text)].map(x => ({s: x.segment, w: !!x.isWordLike})); }
  catch (e) { segs = text.split(/(\s+|[^\p{L}\p{N}'’-]+)/u).filter(Boolean).map(s => ({s, w: /[\p{L}\p{N}]/u.test(s)})); }
  let cp = 0;
  return segs.map(x => { const n = chars(x.s).length, t = {s: x.s, a: cp, b: cp + n, w: x.w, sp: /^\s+$/.test(x.s)}; cp += n; return t; });
}
function edSlots(toks) {  // places between words where a pause or words can go: after a word or its mark, before the space
  const s = new Set([0]); let last = 0;
  toks.forEach((t, k) => { if (t.w && k > 0) s.add(last); if (!t.sp) last = t.b; });
  s.add(last);
  return s;
}
const edText = () => ED.clip ? ED.words : ED.base ? ED.base.text : lines()[ED.i].text;  // ED.clip: a project's clip, its words as the server knows them
const edSub = (a, b) => chars(edText()).slice(a, b).join("");
const sameRes = (a, b) => a === b || (!!a && !!b && a.path === b.path);  // the same audio, also as a new object after a reload
const edHistoryOk = l => l.takes == null || (Array.isArray(l.takes) &&
  l.takes.every(take => typeof take?.text === "string" && typeof take?.res?.path === "string" && take.res.path));
function edTakes(l) {  // the line's takes: the generated one, then every edit (a new generation starts the list again)
  if (!l.res) return [];
  // The inspector may still display the current take. Never overwrite damaged history while painting it.
  if (!edHistoryOk(l)) return [{res: l.res, text: l.text, label: ""}];
  if (!l.takes || !l.takes.some(t => sameRes(t.res, l.res))) l.takes = [{res: l.res, text: l.text, label: ""}];
  return l.takes;
}
function edDesc(o) {
  const w = (a, b) => `“${edSub(a, b)}”`;
  const said = o => sayOf(o) ? t(", said {how}", {how: emoSay(sayOf(o))}) : "";
  if (o.kind === "emotion") return o.desc ? `“${o.desc}”` : `${EMO_LABEL()[o.type] || o.type} · ${ELEVEL()[(o.level || 2) - 1]}`;
  if (o.kind === "pitch") return `${t("{n} semitones", {n: (o.semitones > 0 ? "+" : "−") + Math.abs(o.semitones)})} · ${o.semitones > 0 ? t("higher") : t("lower")}`;
  if (o.kind === "rate") return `${o.factor}× · ${o.factor < 1 ? t("slower") : t("faster")}`;
  if (o.kind === "replace") return `${w(o.start, o.end)} → “${o.text}”${said(o)}`;
  if (o.kind === "delete") return t("{words} removed", {words: w(o.start, o.end)});
  if (o.kind === "insert") return `+ “${o.text}”${said(o)}`;
  return `${o.act === "red" ? t("shorter") : t("pause|added")} · ${EPLEN()[(o.level || 2) - 1]}`;
}
// the label of an edited take is built when it is made, in the language in use then
const edSummary = (ops, enhance) => tj([...ops.map(o => o.kind === "emotion" ? (o.desc ? `“${o.desc}”` : EMO_LABEL()[o.type] || o.type) : o.kind === "pitch" ? t("pitch {n}", {n: (o.semitones > 0 ? "+" : "") + o.semitones})
  : o.kind === "rate" ? `${o.factor}×` : o.kind === "replace" ? `→“${o.text}”` : o.kind === "insert" ? `+“${o.text}”` : o.kind === "delete" ? t("deleted words")
  : o.act === "red" ? t("shorter pause") : t("pause")), ...(enhance ? [t("cleaned up")] : [])]);

const LINE_SUB = () => t("how it is said, or its words; the voice stays");
const edIsOpen = () => !$("editsheet").hidden;
function edShow(i) {  // the editor opens inside line i's row (one line at a time)
  const el = $("editsheet"), row = $("ln" + i); if (!row) return;
  document.querySelectorAll(".ln.editing").forEach(r => r.classList.remove("editing"));
  row.appendChild(el); el.hidden = false; row.classList.add("editing");
  requestAnimationFrame(() => { el.scrollIntoView({block: "nearest", behavior: "smooth"}); });
}
function edHide() {  // folds the editor away; an edit being made carries on (its row shows it)
  const el = $("editsheet"); if (el.hidden) return;
  el.hidden = true; $("edhold").appendChild(el);
  if ($("clipedit").open) $("clipedit").close();  // a clip's editor is a sheet of its own
  document.querySelectorAll(".ln.editing").forEach(r => r.classList.remove("editing"));
  if (ED && !ED.busy) ED = null;
  studioUI.views.clear($("edbody"));
  $("edbody").innerHTML = ""; renderInspector();
}
const NEW_ED = () => ({ops: [], sel: null, form: null, enhance: false, note: "", plan: null, prev: null, err: null, busy: false, job: null, opts: edLoadOpts(), anchor: null,
  mode: "ui", code: "", codeInfo: null, codeErr: null, preview: null});
async function edReady() {
  if (!EDINFO) { try { EDINFO = await api("/api/edit/info"); } catch (e) { toast(t("Editing is not available: {err}", {err: e.message}), 5000); return false; } }
  return true;
}
// A proposed edit may prefill a fresh editor, never replace a user's draft or
// trigger generation for an unrecorded line. Revalidate after loading model info.
async function edStagePhrase(i, text, op, current) {
  const row = lines()[i], recording = row?.res, chapter = abBook();
  const ready = () => current() && !!chapter && abBook() === chapter && abChapterShown() && !abClipSel() &&
    SEL[MODE] === i && lines()[i] === row && recording && row.res === recording && !recording.edit &&
    row.text === text && !row.busy && !row.pending && !row.locked && !row.approved && !ED && !edIsOpen();
  if (!ready() || !await edReady() || !ready()) return toast(t("Try Again"));
  await openEdit(i, ready);
  const owner = ED;
  if (!owner || owner.row !== row || owner.busy || owner.ops.length || edText() !== text) return;
  try {
    if (await edCompile([op], true)) renderEdit();
  } catch (e) {
    if (ED === owner) { owner.err = e.message; renderEdit(); }
  }
}
async function openEdit(i, still = null) {
  const l = lines()[i];
  if (!l) return;
  if (ED && ED.busy) { if (ED.i !== i || ED.row !== l) return toast(t("Line {n} is being edited; wait for it or stop it", {n: ED.i + 1})); edShow(i); return renderEdit(); }
  if (edIsOpen() && ED && ED.i === i) { edHide(); return; }  // Edit again on the open line folds it
  if (!l.res) { const r = await gen(i); if (!r) return; }
  const saved = l.res;
  if (!saved || !await edReady() || lines()[i] !== l || l.res !== saved || ED?.busy || (still && !still())) return;
  if (!edHistoryOk(l)) return toast(t("The saved take history is incomplete. Existing recordings are unchanged."));
  edTakes(l);
  ED = {i, row: l, up: null, ...NEW_ED()};
  edResume();
  edTitle();
  edShow(i);
  renderEdit();
}
function edTitle() {
  if (ED && ED.clip) { $("edtitle").textContent = `${t("Edit Recording")} · ${ED.name}`; $("edsub").textContent = LINE_SUB(); }
  else if (ED && ED.i != null) { $("edtitle").textContent = `${t("Edit Recording")} · ${t("Line {n}", {n: ED.i + 1})}`; $("edsub").textContent = LINE_SUB(); }
}
// ---- the same editor on a project's clip: its words are the Change the Words task's (what the take in use says, as the
// server knows it); Apply shows the plan of one edit_speech/1 step with these edits, which makes a new take of the clip
async function pjEditWords(cid) {
  const c = pjClip(cid), task = ((await pjIntents(cid)) || []).find(x => x.id === "edit-words");
  if (PJ.sel !== cid || pjClip(cid) !== c) return;
  const words = task && ((task.params || []).find(p => p.name === "words") || {}).value;
  if (!c || !words) return toast(t("Transcribe the clip first: the editor works on its words"), 4000);
  if (ED && ED.busy) return toast(t("Line {n} is being edited; wait for it or stop it", {n: ED.i + 1}));
  if (!await edReady() || PJ.sel !== cid || pjClip(cid) !== c) return;
  if (edIsOpen()) edHide();
  ED = {i: null, clip: cid, words, name: c.name || t("the clip"), ...NEW_ED()};
  edResume(); edTitle();
  const el = $("editsheet"); $("clipedit").appendChild(el); el.hidden = false;
  openSheet("clipedit"); renderEdit();
}
$("clipedit").addEventListener("close", () => edHide());
async function edApplyClip() {
  if (!ED.ops.length) return;
  const current = edRequest();
  const cp = (await pjCaps() || {}).edit_speech;
  if (!current()) return;
  const c = pjClip(ED.clip), name = (c && c.name) || t("the clip");
  const step = {op: "edit_speech/1", clip: ED.clip, args: {edits: ED.ops.map(o => ({...o})), text: ED.words, seed: ED.opts.seed},
    what: t("Edit “{name}”: {edits}", {name, edits: tj(ED.ops.map(o => {  // each edit with the words it is on
      const w = o.end > o.start ? chars(ED.words).slice(o.start, o.end).join("") : "";
      return w ? t("{edit} on “{words}”", {edit: edSummary([o], false), words: w}) : edSummary([o], false); }))}),
    model: cp ? cp.name || pjModelName(cp.plugin) : t("Chosen for this computer when it runs"), why: cp && cp.reason ? loc(cp.reason) : ""};
  edHide(); showPlan([step], pjRunPlan);
}
function edCur() {  // {T: the takes, res: the take the edits apply to, k: its index, use: the take in use}
  if (ED.clip) {  // a clip: the take in use (the inspector chooses among its takes)
    const c = pjClip(ED.clip), takes = (c && c.takes) || [], k = pjTake(c), a = k && PJ_ART_V[k];
    const res = k ? {url: artUrl(k, "/audio"), path: k, dur: a ? +a.dur || 0 : 0} : null;
    const T = takes.map(x => x === k ? {res, text: ED.words, label: ""} : {res: {path: x}, text: "", label: ""});  // numbered as the inspector numbers them
    return {T, res, k: Math.max(0, takes.indexOf(k)), use: res};
  }
  const T = edTakes(lines()[ED.i]);
  const use = lines()[ED.i].res, res = ED.base ? ED.base.res : use;
  return {T, res, k: T.findIndex(t => sameRes(t.res, res)), use};
}
function edResume() {  // the take in use: an edit's origin and edits come back (tags to change or add to); otherwise none
  const {T, use} = edCur(), e = use && use.edit, base = e && e.from ? T.find(t => t.res.path === e.from) : null;
  Object.assign(ED, {request: null, sel: null, form: null, prev: null, plan: null, preview: null, codeInfo: null, codeErr: null});
  if (base && (e.uops || e.code)) {
    ED.base = base; ED.ops = (e.uops || []).map(o => ({...o})); ED.enhance = !!e.uenhance;
    ED.mode = e.code ? "code" : "ui"; ED.code = e.code || "";
  } else { ED.base = null; ED.ops = []; ED.enhance = false; ED.mode = "ui"; ED.code = ""; }
  if (ED.ops.length || ED.enhance) edPreview();
}
function renderEdit() {
  if (!ED) return;
  if (!edIsOpen()) return;
  studioUI.views.recording();
  markSources();
  edFoot();
}
// the tags are the model's own syntax: only their explanations are translated
const TAGHELP = () => [
  ['<emo type="sad" level="2">words</emo>       ', "happy angry sad afraid disgusted melancholic surprised calm · level 1-3"],
  ['<emo desc="tense, trembling breath">words</emo>   ', t("an emotion described in a few words (no level)")],
  ["<pitch, semitones=5>words</pitch>           ", "-9 -7 -5 5 7 9"],
  ["<rate, factor=0.8>words</rate>              ", t("0.55-0.99 slower, 1.01-1.95 faster")],
  ['<pause act="ins" level="2"/>                 ', t("add (ins) or shorten (red) a pause · level 1-3")],
  ['<sub targ="new words">old words</sub>        ', t("replace words")],
  ["<ins>new words</ins>                         ", t("insert words")],
  ["<del>words</del>                             ", t("delete words")],
  ["<enhance>the whole line</enhance>            ", t("clean up noise and echo")],
].map(([tag, say]) => tag + say).join("\n") + "\n" + t("One line per pass: each line edits the result of the line before. Tags never nest within a line; edits of the words go on the last line.");
const htmlText = s => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
// stacked edits on exactly the same words (an emotion with a speed and/or pitch) can be one described emotion: one pass
function edMerges() {
  if (!ED.prev || !ED.prev.passes || ED.prev.passes.length < 2) return [];
  const groups = {};
  ED.ops.forEach((o, k) => { if (["emotion", "pitch", "rate"].includes(o.kind)) (groups[o.start + ":" + o.end] ||= []).push(k); });
  return Object.values(groups).filter(g => g.length > 1).map(g => ({ks: g, desc: edMergedDesc(g.map(k => ED.ops[k]))}));
}
function edMergedDesc(ops) {
  const zh = /\p{Script=Han}/u.test(edText()), e = ops.find(o => o.kind === "emotion"), r = ops.find(o => o.kind === "rate"), p = ops.find(o => o.kind === "pitch");
  const part = [];
  // words for the model, in the line's own language (not the interface's): the Chinese ones are in the #i18n block, "model"
  const M = I18N.model;
  if (e) part.push(e.desc ? e.desc : zh ? `${M.levels[(e.level || 2) - 1]}${M.emotions[e.type] || e.type}` : `${["slightly ", "", "very "][(e.level || 2) - 1]}${e.type}`);
  if (r) { const big = r.factor < 0.8 || r.factor > 1.25; part.push(zh ? M.pace + (big ? M.much : "") + M[r.factor < 1 ? "slower" : "faster"] : `${big ? "much " : ""}${r.factor < 1 ? "slower" : "faster"} pace`); }
  if (p) { const big = Math.abs(p.semitones) >= 7; part.push(zh ? M.pitch + (big ? M.much : "") + M[p.semitones > 0 ? "higher" : "lower"] : `${big ? "much " : ""}${p.semitones > 0 ? "higher" : "lower"} pitch`); }
  return part.join(zh ? M.sep : ", ");
}
async function edMerge(ks) {
  const ops = ks.map(k => ED.ops[k]), desc = edMergedDesc(ops), keep = ED.ops.filter((_, k) => !ks.includes(k));
  const merged = [...keep, {kind: "emotion", start: ops[0].start, end: ops[0].end, desc}];
  try { if (!await edCompile(merged, true)) return; }
  catch (e) { return toast(t("Could not merge: {err}", {err: e.message}), 4000); }
  renderEdit(); toast(t("Merged into one description: “{desc}” (change it under its edit if you like)", {desc}), 4000);
}
let EDCODE_T = null;
function edCodeInput(v) {
  const current = edRequest();
  ED.code = v; ED.preview = null; ED.codeInfo = null; edFoot(); clearTimeout(EDCODE_T);
  EDCODE_T = setTimeout(async () => {
    if (!current()) return;
    const lines = ED.code.split("\n").filter(x => x.trim());
    if (!lines.length) { ED.codeErr = null; ED.codeInfo = null; ED.ops = []; ED.enhance = false; }
    else try {
      const r = await api("/api/edit/compile", {path: "", text: edText(), instructions: lines});
      if (!current()) return;
      ED.codeErr = null; ED.codeInfo = r; ED.ops = r.ops; ED.enhance = !!r.enhance;
    } catch (e) { if (!current()) return; ED.codeErr = e.message; ED.codeInfo = null; }
    renderEdit();
  }, 300);
}
async function edMode(m) {
  if (m === ED.mode || (m === "ui" && !ED.mode)) return;
  const current = edRequest();
  if (m === "code") {
    let c = null;
    try { c = ED.ops.length || ED.enhance ? await api("/api/edit/compile", {path: "", text: edText(), ops: ED.ops, enhance: ED.enhance}) : null; }
    catch (e) { if (current()) toast(e.message, 4000); return; }
    if (!current()) return;
    ED.code = c ? c.instruction : htmlText(edText()); ED.codeInfo = c; ED.codeErr = null;
    ED.mode = "code"; ED.sel = null; ED.form = null;
  } else {
    const lines = (ED.code || "").split("\n").filter(x => x.trim());
    if (lines.length) {
      try {
        const r = await api("/api/edit/compile", {path: "", text: edText(), instructions: lines});
        if (!current()) return;
        if (r.visual === false) return toast(t("This code stays in Code: a line edits the new words in a way the visual view cannot show (it shows one emotion, description, pitch or speed on exactly a word edit's new words)."), 6000);
        ED.ops = r.ops; ED.enhance = !!r.enhance;
      }
      catch (e) { if (!current()) return; ED.codeErr = e.message; renderEdit(); return toast(t("Fix the code first: {err}", {err: e.message}), 5000); }
    } else { ED.ops = []; ED.enhance = false; }
    ED.mode = "ui"; await edPreview();
  }
  renderEdit();
}
const edKey = () => JSON.stringify([ED.row?.text, ED.row?.voice, ED.row?.res?.path, edCur().res?.path,
  ED.mode === "code" ? (ED.code || "").trim() : [ED.ops, ED.enhance], {...ED.opts, num_steps: 0}]);
function edAddTake(res, r, text, snap) {  // a new take of the line, now in use
  const l = lines()[ED.i];
  const ops = r.ops || [], enhance = /^<enhance>/.test(r.instruction || "") || /\n<enhance>/.test(r.instruction || "");
  const label = edSummary(snap && snap.ops.length ? snap.ops : ops, snap ? snap.enhance : enhance) + (r.options && r.options.num_steps < (ED.opts.num_steps || 32) ? " " + t("(draft)") : "");
  const from = edCur().T.find(t => t.res.path === (res.edit && res.edit.from));
  res.edit = {ops, enhance, instruction: r.instruction, options: r.options, use_xvector: r.use_xvector, from: res.edit ? res.edit.from : null, label, passes: r.passes,
              fromText: text, uops: snap ? snap.ops : null, uenhance: snap ? snap.enhance : enhance, code: snap ? snap.code : null};
  edTakes(l).push({res, text: r.target_text || text, label});
  l.res = res; l.text = r.target_text || text;
  ED.base = from || null;
  edResume();  // its edits stay as tags on the take they were made from, to change or add to
  render();
}
function edKeepPreview() {
  if (!edPreviewOk()) return;
  const p = ED.preview, n = ED.i + 1;
  edAddTake(p.res, p.r, p.text, p.snap);
  edHide(); toast(t("Line {n}: the preview you heard is now in the chapter", {n}));
}
const KCOL = {emotion: "#a550d6", pitch: "#0a7aff", rate: "#1f9d55", replace: "#e8336a", delete: "#d70015", insert: "#e07800", pause: "#a2845e"};
const edRateText = f => `${(+f).toFixed(2)}× · ${+f < 1 ? t("slower") : +f > 1 ? t("faster") : t("same")}`;
function edRate(v, render) {
  let f = Math.round(+v * 100) / 100;
  if (f === 1) f = ED.form.factor < 1 ? 1.01 : 0.99;  // the model has no 1.00: the next step past it
  ED.form.factor = f; ED.form.err = null;
  if (render) return renderEdit();
  const o = $("edrate"); if (o) o.textContent = edRateText(f);
}
const TIPS = () => ({
  quality: t("How many refinement steps the model takes to turn the edit into sound. More steps: finer detail and fewer artefacts, but slower; time grows with the steps (on this Mac about 8 s at 10 steps and 20-24 s at 32 for a 5 s line). Draft is for trying edits out (Preview always uses it); Best is the makers' setting."),
  steps: t("The same as Quality, one step at a time (1-32). Below about 8 the sound gets rough; above 32 nothing was measured."),
  guidance: t("How far the result is pushed toward the edit, past what the model would do on its own (classifier-free guidance: v = v_edit + g · (v_edit − v_plain)). 1.0 is the makers' setting. Higher: a more pronounced edit, but it can exaggerate, sound forced or add artefacts. Lower: subtler and more natural, but an edit may barely show. 0 skips the second pass of the network: about twice as fast, the mildest result."),
  voice: t("Speaker guidance: the original speaker's voice print steers the result toward the same voice. On (recommended): the voice stays (measured: like the original as its own other lines are, or more). It may hold back a big emotional change a little. Auto: the makers' rule, off for emotion and clean-up alone; with it off, an emotion edit moved the voice as far as another character's. Off: never used."),
  strength: t("How hard speaker guidance pulls toward the original voice (0-3). 1.5 is the makers' setting and kept the voice best when measured; 3.0 kept it less well (the pull overshoots and colours the sound). Lower lets the voice move with the edit."),
  solver: t("How the steps are taken. Euler (the makers' default) runs the network once per step: fastest. Midpoint runs it twice per step and RK4 four times: about 2x and 4x the time, more accurate with few steps. At 32 steps the difference is small; Midpoint at 10 steps costs about as much as Euler at 20."),
  seed: t("The random start of the take. The same seed with the same edits and settings gives the same take; another seed gives another performance of the same edits. No better or worse: try a few and keep the best. Makers' Defaults resets every setting."),
});
function edOpt(k, v) { ED.opts[k] = v; if (k === "use_xvector" && v === true && !ED.opts.speaker_scale) ED.opts.speaker_scale = 1.5; edSaveOpts(); renderEdit(); }
const edGo = () => $("edgo"), edSt = () => $("edstatus");
function edFoot() {
  const go = edGo(), st = edSt();
  if (!ED || !go || !st) return;
  const code = ED.mode === "code", n = code ? (ED.codeErr || !(ED.code || "").trim() || !ED.codeInfo ? 0 : Math.max(1, ED.ops.length + (ED.enhance ? 1 : 0))) : ED.ops.length + (ED.enhance ? 1 : 0);
  const pv = $("edprev");
  if (pv) pv.hidden = !!ED.clip;  // a clip's edit runs as a plan: no draft here
  if (ED.clip) {
    go.className = "btn primary"; go.disabled = !n; go.title = t("Shows the plan first; nothing changes before Run");
    go.innerHTML = `${ic("wave")}${n > 1 ? t("Apply {n} Edits", {n}) : t("Apply Edit")}`;
    st.innerHTML = ED.err ? `<span class="ed-err">${esc(ED.err)}</span>` : "";
    return;
  }
  if (pv) { pv.innerHTML = `${ic("play")}${edPreviewOk() ? t("Play Preview") : t("Preview")}`; pv.disabled = ED.busy || !EDINFO.available || !n; pv.title = t("Hear these edits now: a quick draft (10 steps), not used until you keep it"); }
  if (ED.busy) { go.innerHTML = `${ic("stop")}${t("Stop")}`; go.className = "btn"; go.disabled = false; if (pv && ED.busyPreview) pv.innerHTML = `<span class="spin"></span>${t("Preview")}`; return; }
  go.className = "btn primary"; go.innerHTML = `${ic("wave")}${n > 1 ? t("Apply {n} Edits", {n}) : t("Apply Edit")}`;
  go.title = edPreviewOk() ? t("Keep the preview you heard as the new take (it is not made again)") : t("Make these edits at {n} steps", {n: ED.opts.num_steps});
  if (edPreviewOk()) go.innerHTML = `${ic("check")}${t("Apply Preview")}`;
  go.disabled = !EDINFO.available || !n;
  const passes = code ? (ED.codeInfo ? ED.codeInfo.passes.length : 1) : (ED.prev && ED.prev.passes ? ED.prev.passes.length : 1);
  if (!ED.statusMsg) st.innerHTML = ED.err ? `<span class="ed-err">${esc(ED.err)}</span>` : n ? `<span>${esc(passes > 1 ? tn(n, "1 change, made in {p} passes", "{n} changes, made in {p} passes", {p: passes}) : tn(n, "1 change, made in one pass", "{n} changes, made in one pass"))}</span>` : "";
}
// selection in the line: words (drag or Shift-click), a place between words, or an edit
function edSelect(sel, keepForm) {
  ED.sel = sel;
  if (!keepForm) ED.form = null;
  else if (ED.form && sel && (sel.p != null) !== EPOINT.includes(ED.form.kind)) ED.form = null;  // a span edit needs words, a point edit a place
  renderEdit();
}
function edSelectAll() { const n = chars(edText()).length; ED.form = ED.form && ED.form.idx < 0 && ESPAN.includes(ED.form.kind) ? ED.form : null; edSelect({a: 0, b: n}, true); }
function edPick(k) {
  const o = ED.ops[k];
  ED.sel = EPOINT.includes(o.kind) ? {p: o.start} : {a: o.start, b: o.end};
  ED.form = {...o, idx: k, mode: o.desc ? "desc" : "type", level: o.level ?? 2, err: null,
             ...(() => { const y = sayOf(o) || {}; return {emoMode: !y.kind ? "none" : y.kind === "pitch" ? "pitch" : y.kind === "rate" ? "rate" : y.desc ? "desc" : "type",
               emoType: y.type || null, emoLevel: y.level || 2, emoDesc: y.desc || "", saySt: y.semitones ?? null, sayFactor: y.factor || null}; })()};
  renderEdit();
}
function edForm(kind) {
  const desc = kind === "describe"; if (desc) kind = "emotion";
  const was = ED.form && ED.form.kind === kind && (kind !== "emotion" || (ED.form.mode === "desc") === desc) ? ED.form : null, idx = -1;  // another kind: a new edit beside it
  if (was) return;
  if (ED.form && ED.form.kind === "emotion" && kind === "emotion" && ED.form.idx < 0) { ED.form.mode = desc ? "desc" : "type"; return renderEdit(); }
  const base = {emotion: {mode: "type", type: null, level: 2, desc: ""}, pitch: {semitones: null}, rate: {factor: 0.85}, replace: {text: edSub(ED.sel.a, ED.sel.b)},
                delete: {}, insert: {text: ""}, pause: {act: "ins", level: 2}}[kind];
  ED.form = {kind, idx, err: null, ...base, ...(desc ? {mode: "desc"} : {}), emoMode: "none", emoType: null, emoLevel: 2, emoDesc: "", saySt: null, sayFactor: null};
  renderEdit();
  const t = $("edbody").querySelector('[data-fid="text"], [data-fid="desc"]'); if (t) { t.focus(); t.select?.(); }
}
function edSet(k, v) { ED.form[k] = v; ED.form.err = null; renderEdit(); }
function edOpFromForm() {
  const f = ED.form, s = ED.sel, o = {kind: f.kind, start: s.p ?? s.a, end: s.p ?? s.b};
  if (f.kind === "emotion") {
    if (f.mode === "desc") { if (!(f.desc || "").trim()) throw new Error(t("Describe how it should sound")); o.desc = f.desc.trim(); }
    else { if (!f.type) throw new Error(t("Choose an emotion")); o.type = f.type; o.level = f.level; }
  } else if (f.kind === "pitch") { if (f.semitones == null) throw new Error(t("Choose how much higher or lower")); o.semitones = f.semitones; }
  else if (f.kind === "rate") o.factor = f.factor;
  else if (f.kind === "replace" || f.kind === "insert") {
    if (!(f.text || "").trim()) throw new Error(f.kind === "replace" ? t("Type the new words") : t("Type the words to add"));
    o.text = f.text;
    if (f.emoMode === "type") { if (!f.emoType) throw new Error(t("Choose an emotion for the new words")); o.say = {kind: "emotion", type: f.emoType, level: f.emoLevel || 2}; }
    else if (f.emoMode === "desc") { if (!(f.emoDesc || "").trim()) throw new Error(t("Describe how the new words sound")); o.say = {kind: "emotion", desc: f.emoDesc.trim()}; }
    else if (f.emoMode === "pitch") { if (f.saySt == null) throw new Error(t("Choose how much higher or lower the new words are")); o.say = {kind: "pitch", semitones: f.saySt}; }
    else if (f.emoMode === "rate") { if (!f.sayFactor) throw new Error(t("Choose how fast the new words are")); o.say = {kind: "rate", factor: f.sayFactor}; }
  }
  else if (f.kind === "pause") { o.act = f.act; o.level = f.level; }
  return o;
}
// A delayed answer belongs to one take and one draft. New input invalidates even a
// failed request, so its error cannot appear on a different line.
function edRequest() {
  const owner = ED, token = owner.request = Symbol();
  return () => ED === owner && owner.request === token;
}
async function edCompile(ops, commit = false) {
  const current = edRequest(), form = ED.form;
  try {
    const result = ops.length || ED.enhance
      ? await api("/api/edit/compile", {path: "", text: edText(), ops, enhance: ED.enhance})
      : null;
    if (!current() || (commit && ED.form !== form)) return false;
    ED.prev = result; ED.err = null;
    if (commit) { ED.ops = ops; ED.form = null; ED.sel = null; }
    return true;
  } catch (e) {
    if (current() && (!commit || ED.form === form)) throw e;
    return false;
  }
}
async function edCommit() {
  const f = ED.form; if (!f || !ED.sel) return;
  try {
    const op = edOpFromForm(), ops = f.idx >= 0 ? ED.ops.map((x, k) => k === f.idx ? op : x) : [...ED.ops, op];
    if (!await edCompile(ops, true)) return;
  } catch (e) { f.err = e.message; }
  renderEdit();
}
async function edRemove(k) { ED.ops.splice(k, 1); ED.form = null; ED.sel = null; await edPreview(); renderEdit(); }
async function edClear() { ED.ops = []; ED.form = null; ED.sel = null; ED.plan = null; await edPreview(); renderEdit(); }
async function edPreview() {
  try { await edCompile(ED.ops); }
  catch (e) { ED.prev = null; ED.err = e.message; }
}
async function edPlan() {
  const note = ED.note.trim();
  if (!note) { $("edbody").querySelector('[data-fid="note"]')?.focus(); return; }
  const owner = ED, current = edRequest();
  ED.planning = true; renderEdit();
  try {
    const r = await api("/api/edit/plan", {text: edText(), note});
    if (!current() || ED.note.trim() !== note) return;
    ED.ops = r.ops; ED.plan = r; ED.form = null; ED.sel = null; ED.mode = "ui";
    if (!r.ops.length && !r.cannot) ED.plan.error = t("No edit fits this note; try other words, or add the edits by hand.");
    await edPreview();
  } catch (e) {
    if (current() && ED.note.trim() === note) ED.plan = {error: t("Could not suggest edits: {err}", {err: e.message})};
  } finally {
    owner.planning = false;
    if (ED === owner) renderEdit();
  }
}
function edUse(n) {
  if (!ED || ED.busy || ED.row !== lines()[ED.i]) return;
  const l = lines()[ED.i], take = edTakes(l)[n];  // not `t`: that is the translation function
  if (!take?.res?.url) return toast(t("The recording is no longer available."));
  l.res = take.res; l.text = take.text; edResume();
  render(); renderEdit();
  toast(n ? t("Line {k}: edit {n} is in the chapter", {k: ED.i + 1, n}) : t("Line {k}: the generated take is in the chapter", {k: ED.i + 1}));
}
const edPreviewOk = () => !!(ED && ED.preview && ED.row === lines()[ED.i] && ED.preview.key === edKey());
async function edApply(preview = false, remake = false) {
  if (ED && ED.clip) return preview ? undefined : edApplyClip();
  if (!ED || ED.row !== lines()[ED.i]) return;
  if (!preview && !remake && !ED.busy && edPreviewOk()) return edKeepPreview();  // what you heard is what you get: no new performance
  if (preview && !ED.busy && edPreviewOk()) return playUrl(ED.preview.res.url);  // the same edits and settings: the preview there is
  if (ED.busy) {
    if (ED.stopped) return;
    // A worker can finish before cancellation reaches it. The local decision still wins.
    ED.stopped = true;
    ED.statusMsg = t("Stopping…"); if (edSt()) edSt().textContent = ED.statusMsg;
    try { await api("/api/cancel", {}); } catch (e) { /* discard its result either way */ }
    return;
  }
  const owner = ED, i = ED.i, source = ED.row, selected = source.res;
  const base = edCur().res, text = edText(), key = edKey();
  if (!base) return;
  const code = ED.mode === "code" ? (ED.code || "").split("\n").filter(x => x.trim()) : null;
  const snap = {ops: ED.ops.map(o => ({...o})), enhance: ED.enhance, code: code ? ED.code : null};  // the edits as you made them
  const opts = preview ? {...ED.opts, num_steps: Math.min(ED.opts.num_steps, 10)} : ED.opts;
  if (remake) ED.preview = null;
  ED.request = null; ED.busy = true; ED.busyPreview = preview; ED.stopped = false; ED.err = null; ED.job = `ed_${Date.now()}_${i}`; ED.statusMsg = null; renderEdit();
  const row = !preview ? source : null;  // applying to a line: carried on in its row, the sheet goes away
  if (row) { row.busy = true; row.editing = true; row.job = ED.job; edHide(); render(); watchProgress(); }
  if (edSt()) edSt().innerHTML = `<span class="spin"></span><span>${t("Starting…")}</span>`;
  const poll = setInterval(edPoll, 500);
  let r, failure;
  try {
    r = await api("/api/edit", {path: base.path, text, ops: code ? [] : snap.ops, enhance: code ? false : snap.enhance, instructions: code, options: opts, job: owner.job,
                                 voice: source.voice, ref_id: base.ref_id || source.ref_id || null});
  } catch (e) { failure = e; }
  clearInterval(poll);
  owner.busy = false; owner.busyPreview = false;
  // A chapter switch can reuse the same row number. Bind success and failure
  // to the exact line, selected recording and draft we sent to the worker.
  const current = ED === owner && lines()[i] === source && source.res === selected &&
    (row ? row.job === owner.job : edIsOpen()) && edKey() === key;
  if (row && row.job === owner.job) { row.busy = false; row.editing = false; row.job = null; }
  if (!current) {
    if (ED === owner) { edHide(); ED = null; }
    if (row && lines().includes(row)) render();
    if (row) toast(t("The recording changed. Listen to the current take first."));
    return;
  }
  if (!failure && !owner.stopped) {
    try {
      const res = {...base, url: r.url, path: r.path, dur: r.dur, secs: r.secs, cached: r.cached, reached: null, edit: {from: base.path}};
      const how = (r.passes > 1 ? " " + t("({n} passes)", {n: r.passes}) : "") + (r.use_xvector === false ? " · " + t("voice guidance off") : r.anchor_clips ? " · " + t("voice kept from {n} real clips", {n: r.anchor_clips}) : "");
      const made = (r.cached ? t("From the cache") : t("Made in {s}", {s: t("{n} s", {n: r.secs.toFixed(0)})})) + how;
      if (preview) {
        ED.preview = {res, r, text, key, snap};
        ED.statusMsg = (r.cached ? t("Preview: from the cache at draft quality") : t("Preview: made in {s} at draft quality", {s: t("{n} s", {n: r.secs.toFixed(0)})})) + how;
        playUrl(res.url);
      } else {
        edAddTake(res, r, text, snap);
        ED.statusMsg = made + " · " + t("now in the chapter");
        playUrl(res.url, i);
      }
    } catch (e) { failure = e; }
  }
  if (failure || ED.stopped) {
    ED.statusMsg = null; ED.stopped ||= failure?.raw === "cancelled";
    ED.err = ED.stopped ? t("Stopped") : preview ? t("The preview failed: {err}", {err: failure.message}) : t("The edit failed: {err}", {err: failure.message});
  }
  if (row) {
    render();
    if (ED.stopped) toast(t("Line {n}: edit stopped", {n: i + 1}));
    else if (ED.err) { toast(`${t("Line {n}", {n: i + 1})}: ${ED.err}`, 5000); edShow(i); }  // back to the edits, with the reason
    else toast(t("Line {n} edited: {how}", {n: i + 1, how: ED.statusMsg}), 3500);
  }
  renderEdit();
  if (edSt()) edSt().innerHTML = ED.statusMsg ? `<span>${esc(ED.statusMsg)}</span>` : ED.err ? `<span class="ed-err">${esc(ED.err)}</span>` : "";
  ED.statusMsg = null;
}
async function edPoll() {
  if (!ED || !ED.busy || $("editsheet").hidden) return;  // folded away, the row's own progress (watchProgress) shows it
  const ed = ED, job = ED.job;
  let r; try { r = await api("/api/progress"); } catch (e) { return; }
  if (ED !== ed || !ED.busy || ED.job !== job || ED.statusMsg) return;  // an answer that arrives after its edit finished is stale
  const p = r.progress, st = edSt(); if (!st) return;
  if (!p || p.job !== job) { st.innerHTML = `<span class="spin"></span><span>${r.status && r.status.busy && !(p && p.job === job) ? t("Waiting for the line being generated…") : t("Starting…")}</span>`; return; }
  st.innerHTML = `<span class="spin"></span><span>${esc(workLabel(p))}</span>${workBar(p.progress, ts(p.stage))}`;
}
$("edgo").onclick = () => edApply();
$("edprev").onclick = () => edApply(true);
$("edclose").onclick = () => edHide(); $("edx").onclick = () => edHide();
$("editsheet").addEventListener("keydown", e => {  // Esc: the selection first, then the editor
  if (e.key !== "Escape") return;
  e.preventDefault(); e.stopPropagation();
  if (ED && (ED.sel || ED.form)) edSelect(null); else { const i = ED && ED.i; edHide(); if (i != null) $("ln" + i)?.focus({preventScroll: true}); }
});  // Esc clears the selection first
addEventListener("pointerup", () => { if (ED && ED.dragging) { ED.dragging = false; renderEdit(); } });
[$("edbody")].forEach(box => {  // the words: click, drag or Shift-click words; click a place between them; click an edit
  const tokAt = a => { const t = edTokens(edText()); return t.find(x => x.a <= a && a < x.b) || null; };
  const range = (x, y) => ({a: Math.min(x.a, y.a), b: Math.max(x.b, y.b)});
  box.addEventListener("pointerdown", e => {
    if (!ED || ED.busy || e.button !== 0 || ED.mode === "code") return;
    const opEl = e.target.closest(".ed-script [data-k]");
    if (opEl) { e.preventDefault(); return edPick(+opEl.dataset.k); }
    const slot = e.target.closest(".ed-script .slot");
    if (slot) { e.preventDefault(); return edSelect({p: +slot.dataset.p}, true); }
    const pc = e.target.closest(".ed-script .pc");
    if (!pc) return;
    e.preventDefault();
    const t = tokAt(+pc.dataset.a); if (!t) return;
    const cur = ED.sel && ED.sel.a != null && !(ED.form && ED.form.idx >= 0) ? ED.sel : null;
    ED.anchor = e.shiftKey && cur ? cur : t;
    edSelect(e.shiftKey && cur ? range(cur, t) : {a: t.a, b: t.b}, true);
    ED.dragging = true;
  });
  box.addEventListener("pointerover", e => {
    if (!ED || !ED.dragging) return;
    const pc = e.target.closest(".ed-script .pc"); if (!pc) return;
    const t = tokAt(+pc.dataset.a); if (!t) return;
    const r = range(ED.anchor, t);
    if (!ED.sel || r.a !== ED.sel.a || r.b !== ED.sel.b) { ED.sel = r; studioUI.views.recording(); }
  });
  box.addEventListener("keydown", e => {  // keyboard: Enter or Space on a place between words or an edit
    const el = e.target.closest?.(".ed-script .slot, .ed-script [data-k]");
    if (el && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); if (el.dataset.k != null) edPick(+el.dataset.k); else edSelect({p: +el.dataset.p}, true); }
  });
});

const evClock = s => `${Math.floor(s / 60)}:${(s % 60).toFixed(1).padStart(4, "0")}`;  // a timeline's clock
// ---- loudness of a take (the largest |sample| per 10 ms), for the word being said
const PEAKS = {}, PEAKS_V = {};  // url -> peaks (the largest |sample| per 10 ms): the promise, and the values once known
async function fetchPeaks(url) {
  const res = await fetch(url);
  if (!res.ok) return null;
  const buf = await res.arrayBuffer(), ctx = new OfflineAudioContext(1, 1, 8000);
  const a = await ctx.decodeAudioData(buf), hop = Math.max(1, Math.round(a.sampleRate / 100)), out = new Float32Array(Math.ceil(a.length / hop));
  // A stereo recording may carry the guest on the right channel only.
  for (let channel = 0; channel < a.numberOfChannels; channel++) {
    const x = a.getChannelData(channel);
    for (let i = 0; i < out.length; i++) {
      let peak = out[i];
      for (let j = i * hop, end = Math.min(x.length, j + hop); j < end; j++) {
        const v = Math.abs(x[j]);
        if (v > peak && Number.isFinite(v)) peak = v;
      }
      out[i] = peak;
    }
  }
  return out;
}
async function evPeaks(url) {
  // Short-lived audition exports have no future word-following use.
  if (url.startsWith("blob:")) return fetchPeaks(url).catch(() => null);
  const key = url.replace(/&t=\d+$/, "");
  if (!PEAKS[key]) PEAKS[key] = fetchPeaks(url).then(out => PEAKS_V[key] = out).catch(() => null);
  return PEAKS[key];
}
// ---- the word being said, estimated: no word timings exist for a take (and an edit retimes it), so the words share the
// voiced parts of its recording in proportion to their syllables (a Chinese character is one; an English word, its vowel groups)
const syllables = w => (w.match(/\p{Script=Han}/gu) || []).length + (w.match(/[aeiouy]+/gi) || []).length + (w.match(/\d/g) || []).length || (/\p{L}/u.test(w) ? 1 : 0);
// Keep this playback cache out of chapter autosaves and edit revisions.
const wordTimingCache = new WeakMap();
function wordTimes(url, text, holder) {  // [{a, b (code points of `text`), t0, t1 (s)}] for a take, or null until its loudness is known
  const key = url.replace(/&t=\d+$/, "") + "|" + text, peaks = PEAKS_V[url.replace(/&t=\d+$/, "")];
  const cached = wordTimingCache.get(holder);
  if (cached?.key === key) return cached.v;
  if (!peaks) { evPeaks(url); return null; }
  const top = Math.max(...peaks) || 1, thr = 0.12 * top, voiced = Array.from(peaks, x => x > thr);
  for (let i = 0, gap = 0; i < voiced.length; i++) {  // gaps under 80 ms inside speech count as speech
    if (!voiced[i]) { gap++; continue; }
    if (gap && gap < 8 && i - gap > 0) for (let j = i - gap; j < i; j++) voiced[j] = true;
    gap = 0;
  }
  const cum = [0]; voiced.forEach(v => cum.push(cum[cum.length - 1] + (v ? 0.01 : 0)));
  const V = cum[cum.length - 1] || 0.01, toTime = vt => { let lo = 0, hi = cum.length - 1; while (lo < hi) { const m = (lo + hi) >> 1; if (cum[m] < vt) lo = m + 1; else hi = m; } return lo * 0.01; };
  const toks = edTokens(text), w = toks.map(t => t.w ? syllables(t.s) : 0), W = w.reduce((x, y) => x + y, 0) || 1;
  let acc = 0;
  const v = toks.map((t, n) => { const a = acc / W * V; acc += w[n]; return w[n] ? {a: t.a, b: t.b, t0: toTime(a), t1: toTime(acc / W * V)} : null; }).filter(Boolean);
  wordTimingCache.set(holder, {key, v});
  return v;
}
let LINEFOLLOW = null;
function lineFollow() {  // the chapter: the word of the playing line, highlighted in its row (the same estimate)
  if (!window.CSS || !CSS.highlights) return;
  const p = PLAYER, l = PLAY_I != null ? lines()[PLAY_I] : null;
  if (!l || !l.res || p.paused || p.dataset.url !== l.res.url) {
    if (LINEFOLLOW) { CSS.highlights.delete("ev-now"); LINEFOLLOW = null; } return;
  }
  const wt = wordTimes(l.res.url, l.text, l); if (!wt || !wt.length) return;
  const n = wt.findIndex(x => p.currentTime < x.t1), x = wt[n < 0 ? wt.length - 1 : n], key = `${PLAY_I}:${n}`;
  if (LINEFOLLOW === key) return;
  const node = $("ln" + PLAY_I)?.querySelector(".txt")?.firstChild; if (!node || node.nodeType !== 3 || node.data !== l.text) return;
  LINEFOLLOW = key;
  const C = chars(l.text), r = new Range(); r.setStart(node, C.slice(0, x.a).join("").length); r.setEnd(node, C.slice(0, x.b).join("").length);
  CSS.highlights.set("ev-now", new Highlight(r));
}
["timeupdate", "pause", "ended", "emptied"].forEach(ev => PLAYER.addEventListener(ev, lineFollow));
PLAYER.addEventListener("play", () => { const loop = () => { lineFollow(); if (!PLAYER.paused && PLAY_I != null) requestAnimationFrame(loop); }; loop(); });
