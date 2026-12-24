// ---- add a voice (a sheet): recordings of one speaker, chosen or recorded here, or several speakers to name
function openAdd(how, forSpeaker = null, toVoice = null) {  // how: "record" puts the focus on the Record button (Space or a click starts it), "files" opens the file chooser
  ADD_FOR = forSpeaker;  // forSpeaker: a voice for that speaker of the chapter; toVoice: more clips for that voice
  const one = forSpeaker !== null || toVoice !== null, name = toVoice ?? (forSpeaker !== null ? voiceNameFor(forSpeaker) : null);
  $("addtitle").textContent = toVoice !== null ? t("Add Clips to {name}", {name: voiceName(toVoice)}) : forSpeaker !== null ? t("Add a Voice for {name}", {name: speakerName(forSpeaker)}) : t("Add a Voice");
  $("multi").closest(".gr").style.display = one ? "none" : "";  // one speaker: no search for several
  if (one) $("multi").checked = false;
  if (name !== null) $("addname").value = name;
  const said = toVoice !== null ? (INFO.voices.find(v => v.name === toVoice) || {}).rights || {} : {};  // more clips of a voice: what was said of it
  fillBasis($("addbasis"), said.basis && said.basis !== "designed" ? said.basis : "unknown"); $("addnote").value = said.note || "";
  $("addstatus").textContent = ""; showSplitForm(); openSheet("addsheet");
  if (toVoice !== null) { $("addgo").textContent = t("Add Clips"); $("namewrap").style.display = "none"; }  // after showSplitForm, which sets both
  if (toVoice !== null) $("addstatus").textContent = t("The recordings are cut into clips and added to the {n} clips of {name}.", {n: INFO.voices.find(v => v.name === toVoice)?.refs ?? 0, name: voiceName(toVoice)});
  if (forSpeaker !== null) {
    const n = lines().filter(l => speakerOf(l) === forSpeaker).length, own = INFO.voices.find(v => v.name === name);
    const p = {n, name: speakerName(forSpeaker)}, which = n === 1 ? t("the line of {name}", p) : n === 2 ? t("both lines of {name}", p) : t("all {n} lines of {name}", p);
    $("addstatus").textContent = own ? t("The recordings add clips to {name}, which then speaks {which}.", {name: voiceName(name), which}) : t("The new voice speaks {which}.", {which});
  }
  if (how === "files") $("addfiles").click();
  if (how === "record") setTimeout(() => $("recbtn").focus(), 30); else setTimeout(() => $("addname").focus(), 30);
}
function closeAdd() { if (REC) recStop(); dropSplit(); $("addstatus").textContent = ""; $("addname").value = ""; ADD_FOR = null; $("addsheet").close(); }
$("addbtn").onclick = $("addvoice2").onclick = () => openAdd("files");
$("recvoicebtn").onclick = $("recvoice2").onclick = () => openAdd("record");
$("designbtn").onclick = $("designvoice2").onclick = () => openDesign();
$("addcancel").onclick = closeAdd;
$("addsheet").addEventListener("cancel", e => { e.preventDefault(); closeAdd(); });
const fileNames = (input, out) => { const f = [...input.files]; $(out).textContent = f.length ? f.map(x => x.name).join(", ") : t("No files chosen"); $(out).title = $(out).textContent; };
$("addfiles").onchange = () => fileNames($("addfiles"), "addfilenames");
$("buildfiles").onchange = () => fileNames($("buildfiles"), "buildfilenames");
$("addform").addEventListener("reset", () => setTimeout(() => { fileNames($("addfiles"), "addfilenames"); showSplitForm(); }));
$("buildform").addEventListener("reset", () => setTimeout(() => fileNames($("buildfiles"), "buildfilenames")));
// ---- record from the microphone: each take is a WAV file (mono, 16 bit, the microphone's own sample rate, no processing)
// that is uploaded with the form like a chosen file, and can be played, saved or removed first
const TAKES = [];  // {blob, url, name, secs, note}
let REC = null;    // the recording in progress
const TAP = `class Tap extends AudioWorkletProcessor { process(inputs) { const ch = inputs[0][0]; if (ch) this.port.postMessage(ch.slice(0)); return true; } } registerProcessor("tap", Tap);`;
const clock = s => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;
function wavBlob(chunks, n, sr) {
  const buf = new ArrayBuffer(44 + 2 * n), v = new DataView(buf), w = (o, t) => [...t].forEach((c, i) => v.setUint8(o + i, c.charCodeAt(0)));
  w(0, "RIFF"); v.setUint32(4, 36 + 2 * n, true); w(8, "WAVEfmt "); v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
  v.setUint32(24, sr, true); v.setUint32(28, 2 * sr, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true); w(36, "data"); v.setUint32(40, 2 * n, true);
  let o = 44; for (const a of chunks) for (const x of a) { v.setInt16(o, Math.round(Math.max(-1, Math.min(1, x)) * 32767), true); o += 2; }
  return new Blob([buf], {type: "audio/wav"});
}
function recShow() {
  const b = $("recbtn"), m = $("recmeter");
  $("reclabel").textContent = REC ? t("Recording") : TAKES.length ? t("Record Another Take") : t("Record");
  b.classList.toggle("on", !!REC); $("recpanel").classList.toggle("on", !!REC); b.setAttribute("aria-label", REC ? t("Stop recording") : t("Record"));
  $("rectime").textContent = REC ? clock(REC.n / REC.sr) : "";
  m.style.width = REC ? Math.min(100, Math.round(100 * Math.sqrt(REC.level))) + "%" : "0"; m.classList.toggle("hot", !!REC && REC.level >= 0.98);
}
function renderTakes() {
  $("takes").innerHTML = TAKES.map((tk, i) => `<div class="take"><audio controls preload="metadata" src="${tk.url}"></audio><span class="t${tk.note ? " warn" : ""}" title="${esc(tk.name)}">${clock(tk.secs)}${tk.note ? " · " + t(tk.note) : ""}</span>
    <a class="ib sm" href="${tk.url}" download="${esc(tk.name)}" title="${t("Save this recording as a file")}" aria-label="${t("Save this recording")}">${ic("down")}</a><button class="ib sm" type="button" title="${t("Discard this recording")}" aria-label="${t("Discard this recording")}" onclick="dropTake(${i})">${ic("x")}</button></div>`).join("");
  recShow();
}
function dropTake(i) { URL.revokeObjectURL(TAKES[i].url); TAKES.splice(i, 1); renderTakes(); }
async function recStart() {
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia || !window.AudioWorkletNode) return toast(t("This browser cannot record audio"), 4000);
  let stream;  // unprocessed: echo cancelling, noise suppression and automatic gain change the voice a clone would copy
  try { stream = await navigator.mediaDevices.getUserMedia({audio: {channelCount: 1, echoCancellation: false, noiseSuppression: false, autoGainControl: false}}); }
  catch (e) { return toast(e.name === "NotAllowedError" ? t("Microphone access was refused: allow it for this page, then record again") : t("No microphone: {err}", {err: e.message}), 6000); }
  try {
    const ctx = new AudioContext(), mod = URL.createObjectURL(new Blob([TAP], {type: "application/javascript"}));
    await ctx.audioWorklet.addModule(mod); URL.revokeObjectURL(mod); await ctx.resume();
    const node = new AudioWorkletNode(ctx, "tap", {numberOfInputs: 1, numberOfOutputs: 0, channelCount: 1, channelCountMode: "explicit"});
    const rec = {ctx, stream, node, sr: ctx.sampleRate, chunks: [], n: 0, level: 0, peak: 0};
    node.port.onmessage = e => { const a = e.data; let p = 0; for (const x of a) { const y = Math.abs(x); if (y > p) p = y; }
      rec.chunks.push(a); rec.n += a.length; rec.level = Math.max(p, rec.level * 0.92); rec.peak = Math.max(rec.peak, p); };
    ctx.createMediaStreamSource(stream).connect(node);
    rec.timer = setInterval(recShow, 100); REC = rec; recShow();
  } catch (e) { stream.getTracks().forEach(tr => tr.stop()); toast(t("Could not start recording: {err}", {err: e.message}), 5000); }
}
function recStop() {
  const r = REC; if (!r) return;
  REC = null; clearInterval(r.timer); r.stream.getTracks().forEach(tr => tr.stop()); r.node.port.onmessage = null; r.node.disconnect(); r.ctx.close();
  const secs = r.n / r.sr;
  if (secs < 1) { toast(t("Too short to keep")); return recShow(); }
  const blob = wavBlob(r.chunks, r.n, r.sr), d = new Date(), two = x => String(x).padStart(2, "0");
  const note = r.peak >= 0.999 ? N_("clipped: too loud") : r.peak < 0.03 ? N_("very quiet") : "";  // a key, shown translated
  TAKES.push({blob, url: URL.createObjectURL(blob), secs, note, name: `recording ${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())} ${two(d.getHours())}.${two(d.getMinutes())}.${two(d.getSeconds())}.wav`});
  renderTakes();
}
$("recbtn").onclick = () => REC ? recStop() : recStart();
// ---- several speakers in the recordings: find them, show a sample of each, a voice for every one that gets a name
let SPLIT = null;  // {job, speakers} while the found speakers wait for their names
const watchJob = async (url, show) => { let s; do { await new Promise(res => setTimeout(res, 1000)); s = await api(url); show(s); } while (s.state === "running"); return s; };
function showSplitForm() {
  const on = $("multi").checked || !!SPLIT;
  $("namewrap").style.display = on ? "none" : ""; $("addgo").textContent = SPLIT ? t("Add These Voices") : on ? t("Find Speakers") : t("Add Voice");
  $("castdetails").style.display = on ? "none" : "";  // with several speakers, each one found gets its own gender and age below
  const opt = (v, label) => `<option value="${v}">${label}</option>`;
  const genders = opt("", t("Gender…")) + opt("male", t("Male")) + opt("female", t("Female"));
  const ages = opt("", t("Age…")) + opt("child", t("Child")) + opt("young", t("Young adult")) + opt("middle", t("Middle-aged")) + opt("old", t("Elderly"));
  $("found").innerHTML = !SPLIT ? "" : `<div class="lbl-top">${t("Name the speakers to keep (leave the others empty)")}</div><div class="group">` + SPLIT.speakers.map(x => `<div class="take">
    <button class="ib play" type="button" title="${t("Play a sample of this speaker")}" aria-label="${esc(t("Play a sample of {name}", {name: x.id}))}" data-src="${esc(x.sample)}" onclick="playUrl(${q(x.sample)})">${ic("play")}</button>
    <input class="field" data-sid="${esc(x.id)}" placeholder="${esc(x.id)} · ${esc(t("{t} of speech", {t: clock(x.seconds)}))}" maxlength="40" aria-label="${esc(t("Name for {name}", {name: x.id}))}">
    <select class="field spk-g" data-sid="${esc(x.id)}" aria-label="${esc(t("Gender"))}" title="${esc(t("Without a gender the voice is only cast by hand"))}">${genders}</select>
    <select class="field spk-a" data-sid="${esc(x.id)}" aria-label="${esc(t("Age"))}">${ages}</select></div>`).join("") + `</div>`;
}
$("multi").onchange = showSplitForm;
const working = msg => `<span class="spin"></span><span>${esc(msg)}</span>`;
async function findSpeakers(fd) {
  const st = $("addstatus"); fd.delete("name"); fd.delete("gender"); fd.delete("age"); fd.delete("about");
  $("addgo").disabled = true; st.innerHTML = working(t("Uploading…"));
  try {
    const r = await fetch("/api/voices/split", {method: "POST", body: fd}), j = await r.json().catch(() => ({}));
    if (!r.ok) throw srvError(j.detail, r.statusText);
    const s = await watchJob("/api/voices/split/" + j.job, x => { st.innerHTML = working(`${t("Finding the speakers: {stage}", {stage: ts(x.stage)})}${x.msg ? " · " + ts(x.msg) : ""} · ${t("{n} s", {n: x.elapsed_s.toFixed(0)})}`); });
    if (s.state !== "choose") throw srvError(s.error);
    SPLIT = {job: j.job, speakers: s.speakers}; st.textContent = tn(s.speakers.length, "1 speaker found.", "{n} speakers found."); showSplitForm();
    $("found").querySelector("input")?.focus();
  } catch (err) { st.textContent = t("Could not find the speakers: {err}", {err: err.message}); }
  $("addgo").disabled = false;
}
async function nameSpeakers() {
  const st = $("addstatus"), names = {};
  document.querySelectorAll("#found input").forEach(i => {
    if (!i.value.trim()) return;
    const sel = c => document.querySelector(`#found select.${c}[data-sid="${CSS.escape(i.dataset.sid)}"]`)?.value || "";
    names[i.dataset.sid] = {name: i.value.trim(), gender: sel("spk-g"), age: sel("spk-a"), about: "", basis: $("addbasis").value || "unknown", note: $("addnote").value};
  });
  if (!Object.keys(names).length) { st.textContent = t("Name at least one speaker."); return; }
  $("addgo").disabled = true;
  try {
    await api("/api/voices/split/" + SPLIT.job, names);
    const s = await watchJob("/api/voices/split/" + SPLIT.job, x => { st.innerHTML = working(`${t("Adding {what}", {what: ts(x.stage)})} · ${t("{n} s", {n: x.elapsed_s.toFixed(0)})}`); });
    if (s.state === "failed") throw srvError(s.error);
    const made = tj(s.result.voices.map(v => `${v.voice} (${tn(v.clips, "1 clip", "{n} clips")})`));
    st.textContent = t("Added {names}", {names: made}) + (s.result.errors.length ? " · " + t("not added: {list}", {list: s.result.errors.map(ts).join("; ")}) : "");
    SPLIT = null; $("addform").reset(); while (TAKES.length) dropTake(0); showSplitForm();
    INFO = await api("/api/info"); renderCast(); render(); toast(t("Added {names}", {names: made}), 5000);
  } catch (err) { st.textContent = t("Could not add the voices: {err}", {err: err.message}); }
  $("addgo").disabled = false;
}
async function dropSplit() { if (SPLIT) { fetch("/api/voices/split/" + SPLIT.job, {method: "DELETE"}); SPLIT = null; showSplitForm(); } }
$("addform").onsubmit = async e => {  // upload recordings of one speaker; the voice is built in the background
  e.preventDefault(); if (REC) recStop();
  const form = e.target, fd = new FormData(form), st = $("addstatus");
  if (SPLIT) return nameSpeakers();  // the speakers were found: this press adds the named ones
  if (!form.files.files.length && !TAKES.length) { st.textContent = t("Choose a recording or record one first."); return; }
  if (!form.files.files.length) fd.delete("files");  // the empty entry of an unused file chooser
  TAKES.forEach(t => fd.append("files", t.blob, t.name));
  const clean = fd.get("clean") ? ["music-removal"] : [];
  if ($("multi").checked) return await needModels(["diarize", "asr", "recognition", "emotion", ...clean], t("Finding the speakers")) && findSpeakers(fd);
  if (!fd.get("name").trim()) { st.textContent = t("Give the voice a name."); $("addname").focus(); return; }
  if (!await needModels(["asr", "recognition", "emotion", ...clean], t("Adding a voice"))) return;
  $("addgo").disabled = true; st.innerHTML = working(t("Uploading…"));
  try {
    const r = await fetch("/api/voices/upload", {method: "POST", body: fd}); const j = await r.json().catch(() => ({}));
    if (!r.ok) throw srvError(j.detail, r.statusText);
    let s;
    do {
      await new Promise(res => setTimeout(res, 1000));
      s = await api("/api/voices/upload/" + j.job);
      st.innerHTML = working(`${s.voice}: ${ts(s.stage)}${s.msg ? " · " + ts(s.msg) : ""} · ${t("{n} s", {n: s.elapsed_s.toFixed(0)})}`);
    } while (s.state === "running");
    if (s.state === "failed") throw srvError(s.error);
    const d = s.result.dropped, left = d.short + d.long + d.other_speaker;
    // of a long upload with music removal only the best recorded stretches are cleaned and kept (addvoice --clean_clips)
    const c = s.result.chosen, part = c && c.of > c.clips ? t(": the best recorded of {n} stretches ({mins} of {of} min cleaned)", {n: c.of, mins: c.mins, of: c.of_mins}) : "";
    st.textContent = `${s.voice}: ${tn(s.result.clips, "1 clip added", "{n} clips added")}${part}${left ? " " + t("({n} stretches left out: too short or too long without a pause)", {n: left}) : ""}`;
    INFO = await api("/api/info"); renderCast(); render(); form.reset(); $("addsheet").close();
    while (TAKES.length) dropTake(0);
    const forSpk = ADD_FOR; ADD_FOR = null;
    if (forSpk !== null && INFO.voices.some(v => v.name === s.voice)) setSpeakerVoice(forSpk, s.voice);  // its toast says which lines
    else toast(`${t("Added {name}", {name: s.voice})}: ${tn(s.result.clips, "1 clip", "{n} clips")}${part}`, part ? 8000 : 4000);
    openRefs(s.voice, null);
  } catch (err) { st.textContent = t("Could not add the voice: {err}", {err: err.message}); toast(t("Could not add the voice"), 4000); }
  $("addgo").disabled = false;
};
async function removeVoice(name, sure, check) {
  const v = INFO.voices.find(x => x.name === name); if (!v) return;
  const deletes = !!(v.custom || v.added);
  let message = v.custom ? t("The voice and its clips will be deleted.") : v.added
    ? tn(v.added, "Its audiobook clips are kept, and it can be restored to this bank. The 1 clip added here is deleted.", "Its audiobook clips are kept, and it can be restored to this bank. The {n} clips added here are deleted.")
    : t("Its clips are kept, and it can be restored to this bank.");
  if (deletes) message += " " + t("Audio generated from deleted clips will also be removed from saved chapters and projects. This cannot be undone.");
  if (!sure && !(await ask(t("Remove {name}?", {name: voiceName(name)}), message, t("Remove"), deletes))) return;
  if (check) await check();
  const r = await fetch("/api/voices/" + encodeURIComponent(name), {method: "DELETE"});
  if (!r.ok) return toast(t("Could not remove: {err}", {err: ts((await r.json().catch(() => ({}))).detail || r.statusText)}), 4000);
  INFO = await api("/api/info"); delete DEFAULT_REF[name];
  Object.values(LINES).forEach(L => L.forEach(l => { if (l.voice === name) { l.voice = INFO.narrator || ""; resetLineClips(l); l.sheet = null; } }));
  renderCast(); render(); toast(INFO.narrator ? t("Removed {name}; its lines use the narrator until you choose a voice", {name: voiceName(name)}) : t("Removed {name}", {name: voiceName(name)}), 4000);
}
// ---- a bank built from an audiobook: runs in the background; this shows it, stops it, continues or discards a stopped one
let BUILD_WATCH = null;
let LAST_BUILD = null;
function showBuild(b) {
  LAST_BUILD = b;
  const el = $("buildstatus"), left = (b.unfinished || []).filter(n => !(b.state === "running" && n === b.name));
  let html = "";
  if (b.state === "running") html = `<div>${esc(t("Building {name}: {stage}", {name: b.name, stage: ts(b.stage)}))} · ${clock(b.elapsed_s)}</div>${workBar(b.progress, ts(b.stage))}${b.msg ? `<div>${esc(ts(b.msg))}</div>` : ""}<button class="link" onclick="cancelBuild()">${t("Stop")}</button>`;
  else if (b.state === "done") html = esc(t("Bank {name} is ready: {v} voices, {c} clips", {name: b.name, v: b.result.voices, c: b.result.clips})) + ((b.result.warnings || []).length ? " · " + esc(b.result.warnings.map(ts).join("; ")) : "");
  else if (b.state === "failed") html = `<span class="warn">${esc(t("Building {name} stopped: {err}", {name: b.name, err: ts(b.error || "")}))}</span>`;
  else if (b.state === "cancelled") html = esc(t("Building {name} was stopped.", {name: b.name}));
  html += left.map(n => `<div>${esc(t("Unfinished: {name}", {name: n}))} · <button class="link" onclick="continueBuild(${q(n)})">${t("Continue")}</button> · <button class="link" onclick="discardBuild(${q(n)})">${t("Discard")}</button></div>`).join("");
  el.innerHTML = html;
}
async function watchBuild() {
  let b; try { b = await api("/api/banks/build"); } catch (e) { return; }
  showBuild(b);
  if (b.state === "running" && !BUILD_WATCH) BUILD_WATCH = setInterval(async () => {
    const x = await api("/api/banks/build").catch(() => null); if (!x) return;
    showBuild(x);
    if (x.state !== "running") { clearInterval(BUILD_WATCH); BUILD_WATCH = null; if (x.state === "done") bankChanged(t("The voice bank {name} is ready: choose it in the sidebar", {name: x.name})); }
  }, 2000);
}
async function startBuild(fd) {
  try {
    const r = await fetch("/api/banks/build", {method: "POST", body: fd}), j = await r.json().catch(() => ({}));
    if (!r.ok) throw srvError(j.detail, r.statusText);
    $("buildsheet").close(); $("buildform").reset(); $("buildmsg").textContent = ""; pollProgress(); watchBuild();  // the speech model was unloaded for the build
  } catch (e) { ($("buildsheet").open ? $("buildmsg") : $("buildstatus")).textContent = t("Could not start: {err}", {err: e.message}); }
}
const continueBuild = name => { const fd = new FormData(); fd.append("name", name); startBuild(fd); };
const cancelBuild = () => api("/api/banks/build/cancel", {}).catch(e => toast(e.message, 4000));
async function discardBuild(name, check) {
  if (!(await ask(t("Discard the unfinished build {name}?", {name}), t("Everything it made so far is deleted."), t("Discard"), true))) return;
  if (check) await check();
  await fetch("/api/banks/build/" + encodeURIComponent(name), {method: "DELETE"}); watchBuild();
}
$("bank-build").onclick = () => { $("buildmsg").textContent = ""; fillBasis($("buildbasis")); openSheet("buildsheet"); }; $("build-close").onclick = () => $("buildsheet").close();
$("buildform").onsubmit = async e => {
  e.preventDefault(); const fd = new FormData(e.target); if (!e.target.files.files.length) fd.delete("files");
  if (await needModels(["asr", "recognition", "music-removal", "emotion"], t("Building a voice bank"))) startBuild(fd);
};
$("bank").onchange = e => useBank(e.target.value);
$("narr").onchange = e => setNarrator(e.target.value);
$("bank-new").onclick = () => { $("newbankform").reset(); openSheet("newbanksheet"); };
$("newbankcancel").onclick = () => $("newbanksheet").close();
$("newbankform").onsubmit = e => { e.preventDefault(); const n = $("newbankname").value.trim(); $("newbanksheet").close(); if (n) newBank(n); };
$("bank-save").onclick = () => { const a = document.createElement("a"); a.href = "/api/bank/export"; a.download = ""; document.body.appendChild(a); a.click(); a.remove(); toast(t("Saving the bank to a file…")); };
$("bank-load").onclick = () => $("bank-file").click();
$("bank-file").onchange = e => { const f = e.target.files[0]; e.target.value = ""; if (f) loadBankFile(f); };
$("bank-del").onclick = async () => { const n = INFO.bank.current; if (await ask(t("Delete the voice bank {name}?", {name: n}), t("All its voices and clips are deleted. This cannot be undone."), t("Delete"), true)) deleteBank(n); };
$("keysclose").onclick = () => $("keys").close();

// ---- keyboard: single keys act on the selected line unless a text field has the focus; ⌘ (elsewhere Ctrl) shortcuts work everywhere
function stopAll() {
  if (BJOB && BJOB.state === "running") bookPause(true);
  if (BUSY === "generate") genAll(); else if (BUSY === "direct") directAll();
  else if (Object.values(LINES).some(L => L.some(l => l.busy))) cancelGen();
  PLAYER.pause();
}
