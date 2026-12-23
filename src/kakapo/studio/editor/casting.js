// ---- speakers: the character a line belongs to (its label in the text, else its voice); one voice for all their lines
const speakerOf = l => l.label || l.voice || "";
const speakerName = s => s === "NARRATOR" ? t("Narrator") : s === "OTHER" ? t("Other speakers") : s || t("No speaker");
function speakers() {  // in this chapter, the narrator first, then by number of lines
  const m = new Map();
  lines().forEach(l => { const s = speakerOf(l); if (!m.has(s)) m.set(s, {name: s, n: 0, voices: new Set()}); const x = m.get(s); x.n++; x.voices.add(l.voice); });
  return [...m.values()].sort((a, b) => (b.name === "NARRATOR") - (a.name === "NARRATOR") || b.n - a.n);
}
// in a book: the voice a character has in the book (given in an earlier chapter), when the bank still has it
const bookVoice = s => { const v = MODE === "book" && BOOKCH && !INFO.voices.some(x => x.name === s) ? (BOOKCH.characters || {})[s] : null; return v && INFO.voices.some(x => x.name === v) ? v : null; };
function setSpeakerVoice(s, v, el) {
  if (newVoice(v, el)) return addVoiceFor(s, v);
  const mine = lines().filter(l => speakerOf(l) === s), moved = mine.filter(l => l.voice !== v);
  moved.forEach(l => { l.voice = v; resetLineClips(l); l.sheet = null; });
  const p = {name: speakerName(s), voice: voiceName(v), n: mine.length};
  toast((mine.length === 1 ? t("{name}: 1 line uses {voice}", p) : mine.length === 2 ? t("{name}: both lines use {voice}", p) : t("{name}: all {n} lines use {voice}", p))
    + (moved.length && moved.length < mine.length ? " " + t("({n} changed)", {n: moved.length}) : ""));
  render();
}
function renderSpeakers() {
  setHtml($("spklist"), speakers().map(x => {
    const one = x.voices.size === 1 ? [...x.voices][0] : null, inBook = bookVoice(x.name);
    return `<div class="gr spk" data-spk="${esc(x.name)}">${avatar(one || "", x.name)}<span class="glabel"><b>${esc(speakerName(x.name))}</b><span class="hint">${tn(x.n, "1 line", "{n} lines")}${!one ? " · " + t("{n} voices", {n: x.voices.size}) : ""}${inBook && inBook !== one ? " · " + esc(t("{voice} in the book", {voice: voiceName(inBook)})) : ""}</span></span>
      ${one && INFO.voices.find(v => v.name === one)?.designed ? `<button class="btn sm dsbtn" title="${esc(t("Change the description of {voice} and design it again", {voice: voiceName(one)}))}" onclick="openDesign(${q(x.name)}, ${q(one)})">${t("Redesign…")}</button>`
        : INFO.design_offered && x.name && x.name !== "OTHER" ? `<button class="btn sm dsbtn" title="${esc(t("Design a voice of their own for {name}", {name: speakerName(x.name)}))}" onclick="openDesign(${q(x.name)})"><svg class="i"><use href="#i-sparkles"/></svg>${t("Design…")}</button>` : ""}
      <select class="field" aria-label="${esc(t("Voice for all the lines of {name}", {name: speakerName(x.name)}))}" onchange="setSpeakerVoice(${q(x.name)}, this.value, this)">${one !== null ? voiceOptions(one) : `<option value="" selected disabled>${t("Several voices")}</option>` + voiceOptions("\u0000").replace(/^<option value="" selected disabled>[^<]*<\/option>/, "")}</select></div>`;
  }).join(""));
}
function newVoice(v, el) {  // one of the "new voice" items: put the pop-up back on the voice it showed
  if (v !== "+record" && v !== "+files" && v !== "+design") return false;
  if (el) el.value = [...el.options].find(o => o.defaultSelected)?.value ?? "";
  return true;
}
const voiceNameFor = s => s === "NARRATOR" ? t("Narrator") : s === "OTHER" ? "" : s || "";  // the speaker's name (an audiobook voice of that name gets the clips)
let ADD_FOR = null;  // the speaker a voice is being added for
function addVoiceFor(s, how) {
  if ($("spksheet").open) $("spksheet").close();
  if (how === "+design") return openDesign(s);
  openAdd(how === "+record" ? "record" : "files", s);
}
// ---- a designed voice (Breeze TTS 2, casting/design.py): from a description, made once and kept as clips
let DS_FOR = null;  // the speaker of the chapter a voice is being designed for
let DS_REDO = null, DS_JOB = null;  // a designed voice being made again; the design running now ({job, body, s, hidden})
const dsBook = () => MODE === "book" && BOOKCH && DS_FOR !== null && DS_FOR !== "NARRATOR" && DS_FOR !== "OTHER";
// the voice in the designer's own words (casting/design.py page_words: the choices, who, sentence); the page builds the same
// sentence the designer would, and reads a sentence back into the choices
let DS = {g: "", a: "", pitch: "", timbre: [], pace: "", lang: "zh", typed: false};
const DSW = () => INFO.design_words || {pitch: {}, timbre: {}, pace: {}, who: {zh: {}, en: {}}, zh: {gender: {}, age: {}}};
const dsWho = (g, a, lang) => DSW().who[lang]?.[`${g}|${a}`] || "";
function dsSentence() {
  const W = DSW(), who = dsWho(DS.g, DS.a, DS.lang), Z = W.zh, put = (f, w) => f.replace("{w}", w);
  if (DS.lang === "zh") return [Z.voice.replace("{who}", who), ...(DS.pitch ? [put(Z.pitch, DS.pitch)] : []), ...(DS.timbre.length ? [put(Z.timbre, DS.timbre.join(Z.and))] : []),
    ...(DS.pace ? [put(Z.pace, DS.pace)] : [])].join(Z.sep) + Z.end;
  const parts = [...(DS.pitch ? [W.pitch[DS.pitch]] : []), ...DS.timbre.map(x => W.timbre[x]), ...(DS.pace ? [`${W.pace[DS.pace]} pace`] : [])];
  return `${who}'s voice` + (parts.length ? ": " + parts.join(", ") : "") + ".";
}
function dsRead(text) {  // the choices a sentence names (words it does not know stay in the sentence only)
  const W = DSW(), zh = HAN.test(text), lo = text.toLowerCase(), byLen = o => Object.entries(o).sort((x, y) => y[1].length - x[1].length);
  const out = {lang: zh ? "zh" : "en", pitch: "", timbre: [], pace: "", g: "", a: ""}, Z = W.zh, after = f => f.replace("{w}", "");
  const first = (o, s) => (Object.entries(o).find(([, re]) => new RegExp(re).test(s)) || [""])[0];
  if (zh) {
    out.pitch = (text.match(new RegExp(after(Z.pitch) + "(" + Object.keys(W.pitch).join("|") + ")")) || [])[1] || "";
    out.pace = (text.match(new RegExp(after(Z.pace) + "(" + Object.keys(W.pace).join("|") + ")")) || [])[1] || "";
    out.timbre = Object.keys(W.timbre).filter(k => text.includes(k)).sort((x, y) => text.indexOf(x) - text.indexOf(y)).slice(0, 3);
    out.g = first(Z.gender, text); out.a = first(Z.age, text);
  } else {
    out.pitch = (byLen(W.pitch).find(([, v]) => new RegExp(`(^|[^-\\w])${v}\\b`).test(lo)) || [""])[0];
    out.pace = (byLen(W.pace).find(([, v]) => lo.includes(`${v} pace`)) || [""])[0];
    let rest = lo; out.timbre = byLen(W.timbre).filter(([, v]) => rest.includes(v) && (rest = rest.replace(v, "")) !== null).map(([k]) => k)
      .sort((x, y) => lo.indexOf(W.timbre[x]) - lo.indexOf(W.timbre[y])).slice(0, 3);
    out.g = /\b(man|boy)\b/.test(lo) ? "male" : /\b(woman|girl)\b/.test(lo) ? "female" : "";
    out.a = /\b(boy|girl|child)\b/.test(lo) ? "child" : /\byoung (man|woman|person)\b/.test(lo) ? "young" : /middle-aged/.test(lo) ? "middle" : /elderly|old (man|woman)/.test(lo) ? "old" : "";
  }
  return out;
}
const dsWord = (kind, k) => LANG === "zh" ? k : (DSW()[kind][k] || k);  // a choice in the page's language
const dsSeg = (id, vals, labels, cur, set) => { $(id).innerHTML = vals.map((v, n) => `<button type="button" aria-pressed="${v === cur}" onclick="${set}(${q(v)})">${esc(labels[n])}</button>`).join(""); };
function dsRender(write = true) {
  const W = DSW();
  dsSeg("dsgender", ["male", "female"], [t("Man"), t("Woman")], DS.g, "dsSetG");
  dsSeg("dsage", ["child", "young", "middle", "old"], [t("Child"), t("Young adult"), t("Middle-aged"), t("Elderly")], DS.a, "dsSetA");
  dsSeg("dspitch", Object.keys(W.pitch), Object.keys(W.pitch).map(k => dsWord("pitch", k)), DS.pitch, "dsSetPitch");
  dsSeg("dspace", Object.keys(W.pace), Object.keys(W.pace).map(k => dsWord("pace", k)), DS.pace, "dsSetPace");
  dsSeg("dslang", ["zh", "en"], [I18N.languages.zh, I18N.languages.en], DS.lang, "dsSetLang");
  const full = DS.timbre.length >= 3;
  $("dstimbre").innerHTML = Object.keys(W.timbre).map(k => { const on = DS.timbre.includes(k);
    return `<button type="button" class="chip" aria-pressed="${on}" ${!on && full ? `aria-disabled="true" title="${esc(t("Up to three: unpick one first"))}"` : ""} onclick="dsSetTimbre(${q(k)})">${esc(dsWord("timbre", k))}</button>`; }).join("");
  const chosen = DS.g || DS.a || DS.pitch || DS.timbre.length || DS.pace;
  if (write && !DS.typed) $("dsdesc").value = chosen ? dsSentence() : "";
  const h = $("dshint"); h.classList.toggle("typed", DS.typed);
  h.textContent = DS.typed && chosen ? t("Your own words: choosing below writes the sentence again from the choices.")
    : t("Say only what the voice is: a mood written here is heard in every clip.");
}
function dsChoose(change) { change(); DS.typed = false; dsRender(); }
const dsSetG = v => dsChoose(() => DS.g = DS.g === v ? "" : v);
const dsSetA = v => dsChoose(() => DS.a = DS.a === v ? "" : v);
const dsSetPitch = v => dsChoose(() => DS.pitch = DS.pitch === v ? "" : v);
const dsSetPace = v => dsChoose(() => DS.pace = DS.pace === v ? "" : v);
const dsSetLang = v => dsChoose(() => DS.lang = v);
const dsSetTimbre = v => { if (!DS.timbre.includes(v) && DS.timbre.length >= 3) return; dsChoose(() => DS.timbre = DS.timbre.includes(v) ? DS.timbre.filter(x => x !== v) : [...DS.timbre, v]); };
function dsFrom(text, extra = {}) {  // the choices from a sentence (a suggestion, a voice designed before), the sentence kept as it is
  DS = {...DS, ...dsRead(text), ...extra}; $("dsdesc").value = text; DS.typed = text.trim() !== dsSentence(); dsRender(false);
}
$("dsdesc").addEventListener("input", () => {
  const text = $("dsdesc").value, r = dsRead(text);
  DS = {...DS, pitch: r.pitch, timbre: r.timbre, pace: r.pace, g: r.g || DS.g, a: r.a || DS.a, lang: text.trim() ? r.lang : DS.lang};
  DS.typed = !!text.trim() && text.trim() !== dsSentence(); dsRender(false);
});
async function openDesign(s = null, redo = null) {  // redo: a designed voice to make again (its description can be changed)
  if ($("spksheet").open) $("spksheet").close();
  if (DS_JOB) { DS_JOB.hidden = false; dsShowProgress(DS_JOB.s); return openSheet("dssheet"); }  // one design at a time: show the one running
  if (!await needModels(["breeze-tts-2", "recognition", "emotion"], t("Designing a voice"))) return;
  DS_FOR = s; DS_REDO = redo;
  const d = redo ? INFO.voices.find(x => x.name === redo)?.designed : null;
  $("dstitle").textContent = redo ? t("Redesign {name}", {name: voiceName(redo)}) : s !== null ? t("Design a Voice for {name}", {name: speakerName(s)}) : t("Design a Voice");
  $("dsnamewrap").style.display = dsBook() || redo ? "none" : "";
  $("dsname").value = redo || (s !== null ? voiceNameFor(s) : "");
  $("dssuggest").hidden = !dsBook();
  dsForm(); $("dspick").open = false;  // the description is the voice; the choices are there to change it
  DS = {g: "", a: "", pitch: "", timbre: [], pace: "", lang: (BOOKCH && HAN.test(BOOKCH.book.title)) || LANG === "zh" ? "zh" : "en", typed: false};
  if (d) dsFrom(d.description, d.lang ? {lang: d.lang} : {}); else dsRender();
  $("dsstatus").textContent = d && d.flag && d.flag.length ? t("Last time it did not pass every check: {why}", {why: dspReasons(d.flag)}) : "";
  openSheet("dssheet");
  if (dsBook() && !d) dsSuggest(); else setTimeout(() => (dsBook() || redo ? $("dsdesc") : $("dsname")).focus(), 30);
}
async function dsSuggest() {
  $("dssuggest").disabled = true; $("dsstatus").innerHTML = working(t("Reading what the book says about {name}…", {name: speakerName(DS_FOR)}));
  try {
    const r = await api(`/api/design/suggest?book=${encodeURIComponent(BOOKCH.book.id)}&character=${encodeURIComponent(DS_FOR)}`);
    dsFrom(r.description, {lang: r.lang || DS.lang, ...(r.gender ? {g: r.gender} : {}), ...(r.age ? {a: r.age} : {})});
    $("dsstatus").textContent = r.voice ? t("The description {name} was designed from. Change it and design again.", {name: r.voice})
      : t("From {n} of their lines and {m} sentences that name them. Change it as you like.", {n: r.lines, m: r.mentions});
  } catch (e) { $("dsstatus").textContent = t("Could not suggest a description: {err}", {err: e.message}); }
  $("dssuggest").disabled = false;
}
function closeDesign() {
  if (DS_JOB) { DS_JOB.hidden = true; $("dssheet").close(); toast(t("Still designing {name}: you will be told when it is done", {name: DS_JOB.voice}), 4000); return; }
  DS_FOR = DS_REDO = null; $("dsstatus").textContent = ""; $("dssheet").close();
}
$("dscancel").onclick = closeDesign;
$("dssuggest").onclick = dsSuggest;
$("dssheet").addEventListener("cancel", e => { e.preventDefault(); closeDesign(); });
// ---- the making of a voice, take by take (the designer's reports, kept on the job by the server: now, takes, plan)
const DSP_MOODS = ["happy", "sad", "angry", "fearful", "disgusted", "surprised"];
const mmss = s => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;
function dspReasons(why) {  // the designer's reasons a take was not kept (casting/design.py: problems, why), in words
  return (Array.isArray(why) ? why : String(why || "").split(", ")).filter(Boolean).map(r => {
    let m;
    if (r === "runaway") return t("ran on past its words");
    if (r === "broken") return t("broken audio");
    if (r === "words") return t("words off");
    if (r === "no take") return t("no take");
    if (r === "pitch low") return t("pitch too low for who speaks");
    if (r === "pitch high") return t("pitch too high for who speaks");
    if ((m = r.match(/^like (.+)$/))) return t("too like {voice}", {voice: m[1]});
    if ((m = r.match(/^not the voice \(([\d.]+)\)$/))) return t("not the voice (likeness {v})", {v: m[1]});
    if ((m = r.match(/^words (\d+)% off$/))) return t("{n}% of words off", {n: m[1]});
    if ((m = r.match(/^heard as (\w+)$/))) return t("heard as {mood}", {mood: ml(m[1])});
    if ((m = r.match(/^too little (\w+) \(\+([\d.]+)\)$/))) return t("too little {mood} (+{v})", {mood: ml(m[1]), v: m[2]});
    return ts(r);
  }).join(" · ");
}
function dspWhy(x) {  // a take's checks in words
  if (x.kind === "anchor") return x.kept ? [x.f0 ? t("{n} Hz", {n: Math.round(x.f0)}) : "", x.quality != null ? t("quality {v}", {v: x.quality.toFixed(1)}) : "", x.words != null ? t("{n}% of words off", {n: Math.round(100 * x.words)}) : ""].filter(Boolean).join(" · ")
    : dspReasons(x.why);
  return x.kept ? t("kept") + (x.sim != null ? " · " + t("likeness {v}", {v: x.sim.toFixed(2)}) : "") + (x.lift != null ? " · +" + x.lift.toFixed(2) : "") : dspReasons(x.why);
}
function dspNow(n) {
  if (!n) return "";
  const what = n.kind === "anchor" ? t("Making the voice: take {i} of at most {n}", {i: n.i, n: n.n})
    : n.kind === "calm" ? t("Calm clip {i} of {n}", {i: n.i, n: n.n})
    : t("{mood} clip {i} of {n}", {mood: cap(ml(n.mood)), i: n.i, n: n.n}) + (n.milder ? " · " + t("again, milder") : "");
  return `<div class="dsp-now"><span class="spin"></span><div>${esc(what)}${n.text ? `<q>${esc(n.text)}</q>` : ""}</div></div>`;
}
function dspDot(takes, now, kind, mood, i) {  // one clip: kept, dropped, being made, tried again or to come
  const mine = takes.filter(x => x.kind === kind && x.i === i && (mood == null || x.mood === mood));
  const cur = now && now.kind === kind && now.i === i && (mood == null || now.mood === mood);
  const kept = mine.find(x => x.kept), last = mine[mine.length - 1];
  const cls = kept ? "kept" : cur ? "now" : last && (kind === "calm" || last.milder) ? "drop" : last ? "retry" : "";
  const tip = kept ? dspWhy(kept) : last ? dspWhy(last) : cur ? t("being made") : t("to come");
  return `<span class="dsp-dot ${cls}" title="${esc((last?.text ? "“" + last.text + "” · " : "") + tip)}"></span>`;
}
function dsProgressHtml(s, voice) {
  const takes = (s.takes || []).filter(x => !voice || !x.voice || x.voice === voice), now = s.now && (!voice || !s.now.voice || s.now.voice === voice) ? s.now : null;
  const plan = (s.plan || {})[voice] || Object.values(s.plan || {})[0] || {}, running = s.state === "running";
  const anchors = takes.filter(x => x.kind === "anchor"), calm = takes.filter(x => x.kind === "calm"), moodT = takes.filter(x => x.kind === "mood");
  const designing = anchors.length || (now && now.kind === "anchor") || plan.calm != null;
  const stepCls = (started, finished, warn) => finished ? (warn ? "warn" : "done") : started ? "on" : "";
  let html = `<div class="dsp"><div><div class="dsp-top"><b>${esc(voice || s.voice || "")}</b><span class="small">${mmss(s.elapsed_s || 0)}</span></div>
    ${running ? workBar(s.progress, ts(s.stage)) : ""}
    ${s.description ? `<div class="dsp-desc" style="margin-top:6px">${esc(s.description)}</div>` : ""}</div>`;
  if (running) html += dspNow(now) || `<div class="dsp-now"><span class="spin"></span><div>${esc(ts(s.stage === "starting" ? t("Starting…") : s.msg || s.stage || ""))}</div></div>`;
  if (s.state === "failed") html += `<div class="dsp-err">${esc(ts(s.error || ""))}</div>`;
  html += `<ol class="dsp-steps">`;
  if (designing) {
    const passed = anchors.find(x => x.kept), anchorDone = calm.length || plan.calm != null || (!running && anchors.length);
    html += `<li class="${stepCls(anchors.length || now?.kind === "anchor", anchorDone, anchorDone && !passed)}"><span class="dsp-ic"></span><div><b>${t("The voice")}</b>
      <div class="dsp-sub">${t("One take of a calm sentence from the description, always with the same seed; checked for its words, quality, pitch and how unlike the book's other voices it is.")}</div>
      <div class="dsp-takes">${anchors.map(x => `<span class="${x.kept ? "ok" : "no"}">${x.kept ? "✓" : "✕"} ${t("Take {i}", {i: x.i})}: ${esc(dspWhy(x))}${!x.kept && x.f0 ? " · " + t("{n} Hz", {n: Math.round(x.f0)}) : ""}</span>`).join("")}
      ${anchorDone && !passed ? `<span class="no">${t("Kept the take that failed least; listen to it.")}</span>` : ""}</div></div></li>`;
    const n = plan.calm || 6, kept = calm.filter(x => x.kept).length, calmDone = calm.length >= n || moodT.length || plan.moods;
    html += `<li class="${stepCls(calm.length || now?.kind === "calm", calmDone, calmDone && kept < 3)}"><span class="dsp-ic"></span><div><b>${t("Calm clips")}</b>
      <span class="dsp-dots" style="margin-left:8px">${Array.from({length: n}, (_, k) => dspDot(takes, now, "calm", null, k + 1)).join("")}</span>
      <span class="small" style="margin-left:6px">${calm.length ? t("{k} of {n} kept", {k: kept, n}) : ""}</span>
      <div class="dsp-sub">${t("Cloned from that take, so every clip is the same voice; kept when it still sounds like it.")}</div></div></li>`;
  }
  const skipped = moodT.filter(x => x.skipped), moods = [...(plan.moods || []), ...skipped.map(x => x.mood)];
  const order = DSP_MOODS.filter(m => moods.includes(m)), per = plan.n || 3, mk = m => moodT.filter(x => x.mood === m && x.kept).length;
  const moodsDone = !running && (plan.moods || skipped.length);
  html += `<li class="${stepCls(moodT.length || now?.kind === "mood", moodsDone, moodsDone && order.some(m => !skipped.some(x => x.mood === m) && !mk(m)))}"><span class="dsp-ic"></span><div><b>${t("Moods")}</b>
    <div class="dsp-sub">${t("Each mood said from that voice, three times; kept when the mood model hears that mood rise most and it is still the voice. A clip that misses is made once more, milder.")}</div>
    ${order.length ? `<div class="dsp-moods">${order.map(m => { const sk = skipped.find(x => x.mood === m);
      const last = [...moodT].reverse().find(x => x.mood === m && !x.kept && !x.skipped);
      return `<span class="m">${esc(cap(ml(m)))}</span><span class="dsp-dots">${sk ? "" : Array.from({length: per}, (_, k) => dspDot(takes, now, "mood", m, k + 1)).join("")}</span>
        <span class="why">${sk ? esc(t("not made: the calm voice already sounds {mood} to the mood model", {mood: ml(m)})) : mk(m) ? esc(t("{k} of {n} kept", {k: mk(m), n: per})) : last ? esc(dspWhy(last)) : ""}</span>`; }).join("")}</div>`
      : `<div class="dsp-sub">${running ? t("After the calm clips.") : ""}</div>`}</div></li>`;
  return html + `</ol></div>`;
}
let DS_DONE = null;  // the voice just designed (Hear Its Clips)
function dsGo(mode) {  // the dialog's main button: design, back to the form after a failure, or hear the new voice's clips
  const b = $("dsgo"); b.dataset.mode = mode; b.hidden = mode === "none"; b.disabled = false;
  b.textContent = {design: t("Design"), back: t("Change and Try Again"), hear: t("Hear Its Clips")}[mode] || "";
}
function dsForm() {
  $("dsedit").hidden = false; $("dsprog").hidden = true; $("dscancel").textContent = t("Cancel"); $("dsstatus").textContent = ""; dsGo("design");
}
function dsShowProgress(s) {
  $("dsedit").hidden = true; $("dsprog").hidden = false; if (s.state === "running") dsGo("none");
  $("dscancel").textContent = s.state === "running" ? t("Hide") : t("Close");
  $("dsstatus").textContent = s.state === "running" ? t("It goes on when this is hidden.") : "";
  $("dsprog").innerHTML = dsProgressHtml(s, s.voice);
}
$("dsform").onsubmit = async e => {
  e.preventDefault(); const st = $("dsstatus"), mode = $("dsgo").dataset.mode;
  if (mode === "back") return dsForm();  // after a failure: the form again, to change the description
  if (mode === "hear") { const v = DS_DONE; DS_FOR = DS_REDO = null; $("dssheet").close(); return openRefs(v, null); }
  const body = {description: $("dsdesc").value.trim(), gender: DS.g, age: DS.a, lang: DS.lang};
  if (dsBook()) Object.assign(body, {book: BOOKCH.book.id, character: DS_FOR});
  else body.name = $("dsname").value.trim();
  if (!body.name && !dsBook() && DS_REDO) body.name = DS_REDO;
  if (!body.description) { st.textContent = t("Describe the voice, or choose it below."); return $("dsdesc").focus(); }
  if (!dsBook() && !body.name) { st.textContent = t("Give the voice a name."); return $("dsname").focus(); }
  $("dsgo").disabled = true; st.innerHTML = working(t("Starting…"));
  let j;
  try { j = await api("/api/voices/design", body); } catch (err) { st.textContent = t("Could not design the voice: {err}", {err: err.message}); $("dsgo").disabled = false; return; }
  const forSpk = DS_FOR;
  DS_JOB = {job: j.job, voice: j.voice, body, hidden: false, s: {state: "running", voice: j.voice, frac: 0, stage: "starting", description: body.description, elapsed_s: 0}};
  dsShowProgress(DS_JOB.s);
  let s;
  try {
    do {
      await new Promise(res => setTimeout(res, 1000));
      s = await api("/api/voices/upload/" + j.job); s.description = s.description || body.description; DS_JOB.s = s;
      if ($("dssheet").open) dsShowProgress(s);
    } while (s.state === "running");
  } catch (err) { s = {...DS_JOB.s, state: "failed", error: err.message}; }
  const hidden = DS_JOB.hidden; DS_JOB = null; $("dsgo").disabled = false;
  if (s.state === "failed") {
    if (hidden) toast(t("Could not design {name}: {err}", {name: j.voice, err: ts(s.error)}), 9000);
    else { dsShowProgress(s); dsGo("back"); }
    return;
  }
  INFO = await api("/api/info"); delete DEFAULT_REF[s.voice];
  // a voice designed again has new clips: what was made from the old ones is made again
  Object.values(LINES).forEach(L => L.forEach(l => { if (l.voice === s.voice) { resetLineClips(l); } }));
  renderCast();
  if (body.book && BOOKCH) BOOKCH.characters = {...(BOOKCH.characters || {}), [forSpk]: s.voice};
  if (forSpk !== null) setSpeakerVoice(forSpk, s.voice); else render();
  const moods = DSP_MOODS.filter(m => (s.takes || []).some(x => x.kind === "mood" && x.mood === m && x.kept));
  toast(t("Designed {name}: calm clips and {n} moods", {name: s.voice, n: moods.length}) + (s.flag && s.flag.length ? " · " + t("it did not pass every check ({why}): listen to it", {why: dspReasons(s.flag)}) : ""), 8000);
  if (!hidden) { DS_DONE = s.voice; dsShowProgress(s); dsGo("hear"); }
};
// ---- the voices automatic casting may choose (per bank; null: any voice of the bank)
const castable = () => INFO.voices.filter(v => v.castable && v.name !== INFO.narrator);
function castPool() {
  let p = null; try { p = JSON.parse(pref("pool." + INFO.bank.current) || "null"); } catch (e) {}
  return Array.isArray(p) ? p.filter(v => castable().some(x => x.name === v)) : null;
}
function setPool(p) { pref("pool." + INFO.bank.current, p ? JSON.stringify(p) : ""); renderPool(); }
function renderPool() {
  const pool = castPool(), all = castable(), others = INFO.voices.length - all.length - (INFO.voices.some(v => v.name === INFO.narrator) ? 1 : 0);
  setHtml($("poolgroup"), `<div class="gr"><label for="poolall" class="glabel">${t("Any voice of the bank")}<span class="hint">${tn(all.length, "1 voice with a voice card", "{n} voices with a voice card")}${others > 0 ? " · " + t("{n} without one", {n: others}) : ""}</span></label>
      <input class="switch" type="checkbox" role="switch" id="poolall" ${pool ? "" : "checked"} onchange="setPool(this.checked ? null : castable().map(v => v.name))"></div>`
    + (pool ? all.map((v, k) => `<div class="gr"><label class="glabel pv" for="pool${k}">${avatar(v.name)}${esc(voiceName(v.name))}</label>
      <input type="checkbox" id="pool${k}" ${pool.includes(v.name) ? "checked" : ""} onchange="setPool(castable().map(x => x.name).filter((n, j) => j === ${k} ? this.checked : castPool().includes(n)))"></div>`).join("") : ""));
  $("recastbtn").disabled = $("recastallbtn").disabled = !!pool && !pool.length || !lines().length;
}
// who a chapter of your own's speakers are, when its template says (templates/__init__.py [[cast]]): cast with no LLM
const ownProfiles = () => MODE === "own" && OWNCH && OWNCH.cast && Object.keys(OWNCH.cast).length ? OWNCH.cast : null;
async function recast(everyone, only) {  // the characters without a voice; everyone: all of them again; only: just these (a template's speakers, after a split)
  const L = lines(), info = $("recastinfo"), pool = castPool(), book = MODE === "book" && BOOKCH ? BOOKCH.book.id : null, profiles = ownProfiles();
  $("recastbtn").disabled = $("recastallbtn").disabled = true;
  info.innerHTML = working(INFO.llm || (only && profiles) ? t("Casting…") : t("Loading the LLM (first time ~1 min)…"));
  try {
    const r = await api("/api/cast", {lines: L.map(l => ({label: l.label || l.voice, voice: l.voice, text: l.text})), voices: pool, book, everyone: !!everyone,
      ...(profiles && !everyone ? {profiles} : {}), ...(only ? {only} : {})});
    let moved = 0;
    r.voices.forEach((v, k) => { const l = L[k]; if (l && v && v !== l.voice) { l.voice = v; resetLineClips(l); l.sheet = null; moved++; } });
    if (Object.keys(r.cast || {}).length) INFO.llm = true;
    if (book && r.characters && BOOKCH && BOOKCH.book.id === book) BOOKCH.characters = r.characters;
    render(); renderSpeakers();
    const kept = Object.entries(r.kept || {}).map(([c, v]) => t("{name} → {voice} (as in the book)", {name: c, voice: voiceName(v)}));
    const got = kept.concat(Object.entries(r.cast || {}).map(([c, m]) => `${c} → ${voiceName(m.voice)}`));
    info.textContent = !got.length && !(r.unknown || []).length ? t("Every speaker already has a voice.")
      : tj(got) + ((r.unknown || []).length ? (got.length ? " · " : "") + t("no voice found: {names}", {names: tj(r.unknown)}) : "") + " · " + tn(moved, "1 line changed", "{n} lines changed");
    if (only) toast(t("Cast from the template: {who}", {who: info.textContent}), 7000);
    renderPool(); return r;
  } catch (e) { info.textContent = t("Casting failed: {err}", {err: e.message}); if (only) toast(info.textContent, 6000); }
  renderPool(); return null;
}
async function recastAll() {
  const inBook = MODE === "book" && BOOKCH;
  if (await ask(t("Cast everyone again?"), t("Every character of this chapter who has no voice of their own in the bank is cast again, also those you gave a voice by hand. Lines that change voice lose their audio and are generated again.")
      + (inBook ? t(" The new voices are also used in the chapters of this book split from now on; chapters already split keep theirs.") : ""), t("Cast Again"))) recast(true);
}
$("recastbtn").onclick = () => recast(false); $("recastallbtn").onclick = recastAll;

function openSpeakers(s) {
  renderSpeakers(); renderPool(); $("recastinfo").textContent = ""; openSheet("spksheet");
  const row = s != null && [...$("spklist").children].find(r => r.dataset.spk === s);
  (row ? row.querySelector("select") : $("spklist").querySelector("select"))?.focus();
}
function speakerHint(l) {  // in the inspector: give the line's voice to all the lines of its speaker
  const s = speakerOf(l), mine = lines().filter(x => speakerOf(x) === s);
  if (mine.length < 2) return "";
  return mine.every(x => x.voice === l.voice)
    ? `<div class="small">${esc(mine.length === 2 ? t("Both lines of {name} use this voice.", {name: speakerName(s)}) : t("All {n} lines of {name} use this voice.", {n: mine.length, name: speakerName(s)}))} <a href="#" style="white-space:nowrap" onclick="openSpeakers(${q(s)}); return false">${t("Speakers…")}</a></div>`
    : `<div><button class="btn" onclick="setSpeakerVoice(${q(s)}, ${q(l.voice)})">${ic("people")}${esc(mine.length === 2 ? t("Use for Both Lines of {name}", {name: speakerName(s)}) : t("Use for All {n} Lines of {name}", {n: mine.length, name: speakerName(s)}))}</button></div>`;
}
$("speakersbtn").onclick = () => { const L = lines(), l = L[SEL[MODE]]; openSpeakers(l ? speakerOf(l) : null); };
$("spkdone").onclick = () => $("spksheet").close();
