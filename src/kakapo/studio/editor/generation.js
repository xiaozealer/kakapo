// ---- speed and strength of a line: defaults from the server; a value equal to the default is stored as none
const DEF = () => ({speed: 1, gain: 0, pitch: 0, volume: 0, hold: 1, mix: 0.3, dstr: INFO.defaults?.delivery_strength ?? 0.5, mstr: INFO.defaults?.mood_strength ?? 0.7});
const PLAIN_VAL = {speed: 1, gain: 0, hold: 1, mix: 0.3};  // pitch and volume: none (Auto, as generated) at 0  // stored as a number; the strengths are stored as none when at their default
const mixed = l => canMix(l) && !!l.mood2;
const fmtMix = v => { const l = lines()[SEL[MODE]] || {}; return `${pct(1 - v)} ${ml(l.mood)} · ${pct(v)} ${ml(l.mood2)}`; };  // of the selected line (the inspector's)
const fmtDb = v => (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v).toFixed(v % 1 ? 1 : 0) + " dB";
const speedOK = () => can("speed");  // IndexTTS, both versions: the studio stretches the speech codes' frames (the official 2.0 has no pace control); VoxCPM2 has no pace input
const fmtHold = v => v <= 1 ? t("Off") : v.toFixed(1).replace(/\.0$/, "") + "×";
const strengthKind = l => l.delivery_id && fact("delivery") ? "dstr" :l.mood && !["auto", "neutral"].includes(l.mood) ? "mstr" : null;
const pct = v => Math.round(100 * v) + "%";
const fmtSpeed = v => v.toFixed(2).replace(/0$/, "") + "×";
function perfVal(l, k) { return l[k] ?? DEF()[k]; }
function perfChanged(l) { const k = strengthKind(l); return (mixed(l) && (l.mix ?? 0.3) !== 0.3) || (speedOK() && (l.speed ?? 1) !== 1) || (k && l[k] != null) || !!l.gain || l.pitch != null || l.volume != null || (l.hold ?? 1) > 1; }
function perfTag(l) {  // on the line: what differs from the defaults
  const k = strengthKind(l), parts = [];
  if (speedOK() && (l.speed ?? 1) !== 1) parts.push(fmtSpeed(l.speed));
  if (mixed(l)) parts.push(`+ ${ml(l.mood2)} ${pct(l.mix ?? 0.3)}`);
  if (k && l[k] != null) parts.push(k === "dstr" ? t("delivery {pct}", {pct: pct(l[k])}) : t("mood {pct}", {pct: pct(l[k])}));
  if ((l.hold ?? 1) > 1) parts.push(t("hold {hold}", {hold: fmtHold(l.hold)}));
  if (l.pitch != null) parts.push(t("pitch {pitch}", {pitch: fmtPitch(l.pitch)}));
  if (l.volume != null) parts.push(fmtVol(l.volume));
  if (l.gain && l.volume == null) parts.push(fmtDb(l.gain));
  return parts.join(" · ");
}
function slider(id, label, k, l, i, min, max, step, fmt, ends, off, hint) {
  const auto = ["pitch", "volume"].includes(k), v = perfVal(l, k), d = DEF()[k], changed = !off && l[k] != null && (auto || l[k] !== d);
  return `<div class="slider${off ? " off" : ""}" title="${esc(hint)}">
    <div class="sl-head"><label for="${id}">${label}</label><output id="${id}-v" class="${changed ? "chg" : ""}">${off ? "" : fmt(auto ? l[k] ?? null : v)}</output></div>
    <input type="range" id="${id}" min="${min}" max="${max}" step="${step}" value="${v}" list="${id}-d" ${off ? "disabled" : ""}
      aria-valuetext="${off ? t("not used") : fmt(v)}" oninput="$('${id}-v').textContent = (${fmt.name})(+this.value)"
      onchange="setPerf(${i}, '${k}', +this.value, '${id}')" ondblclick="setPerf(${i}, '${k}', null, '${id}')">
    <datalist id="${id}-d"><option value="${d}"></option></datalist>
    <div class="sl-ends"><span>${ends[0]}</span><span>${ends[1]}</span></div></div>`;
}
function perfSection(l, i) {
  if (!INFO.defaults)  // a studio started before speed and strength existed: it would ignore them and return the same audio
    return `<div class="isec"><h3>${t("Performance")}</h3><div class="small">${t("Speed and strength need a newer studio server than the one running. Restart the studio, then reload this page.")}</div></div>`;
  const k = strengthKind(l), sp = speedOK();
  const strength = k === "dstr"
    ? slider("pf-str", t("Delivery strength"), "dstr", l, i, 0, 1, 0.05, pct, [t("Voice's own"), t("Delivery clip's")], false,
        t("How much of the director's delivery clip the line copies. Double-click to reset."))
    : k === "mstr"
    ? slider("pf-str", `${t("Mood strength")} <span class="small">(${esc(ml(l.mood))})</span>`, "mstr", l, i, 0.1, 1, 0.05, pct, [t("Subtle"), t("Strong")], false,
        t("How strongly the model is asked for the mood. Double-click to reset."))
    : slider("pf-str", t("Strength"), "mstr", l, i, 0.1, 1, 0.05, pct, [t("Subtle"), t("Strong")], true,
        t("Choose a mood or direct the line to set how strongly it is applied."));
  const words = vox() && !k && (l.words || "").trim();  // Drama 3, VoxCPM2: the director's words, at the Strength under Models
  return `<div class="isec"><h3>${t("Performance")}</h3>
    ${sp ? slider("pf-speed", t("Speed"), "speed", l, i, 0.5, 1.5, 0.05, fmtSpeed, [t("Slower"), t("Faster")], false,
        t("How fast the line is spoken. Double-click to reset.")) : ""}
    ${words ? `<div class="kv"><span>${t("Strength")}</span><span class="num">${pct(INFO.direction ?? 1)}</span></div>
        <div class="small" style="line-height:1.45">${esc(wordsStrength())}</div>`
      : vox() && !k ? "" : strength}
    ${!k && !words ? `<div class="small">${t("Choose a mood or direct the line to set its strength.")}</div>` : ""}
    ${mixed(l) ? slider("pf-mix", t("Balance"), "mix", l, i, 0.1, 0.5, 0.05, fmtMix, [esc(t("Mostly {mood}", {mood: ml(l.mood)})), t("Equal parts")], false,
        t("How much of the second mood is mixed into the first. Double-click to reset.")) : ""}
    ${(!can("pitch") ? ""  // VoxCPM2 has no pitch input
          : slider("pf-pitch", t("Pitch"), "pitch", l, i, -40, 100, 5, fmtPitch, [t("Lower"), t("Higher")], false,
              t("How much higher or lower than the voice's usual pitch. The studio generates up to three takes and keeps the closest. Double-click for Auto (as generated).")))
        + slider("pf-vol", t("Loudness"), "volume", l, i, -12, 12, 1, fmtVol, [t("Quieter"), t("Louder")], false,
          t("How much louder or quieter than the voice's usual level. Double-click for Auto (as generated)."))
        + (can("hold") ? slider("pf-hold", t("Hold last syllable"), "hold", l, i, 1, 4, 0.5, fmtHold, [t("As spoken"), t("Drawn out")], false,
            t("Draws out the line's last syllable, as in a call or a shout. Double-click to turn off.")) : "")}
    ${vox() && !sp && !can("pitch") && !can("hold") ? `<div class="small" style="line-height:1.45">${t("{model} has no input for speed, pitch or holding a syllable; a mood or the director's word reaches it as words before the line.", {model: voxName()})}</div>` : ""}
    <div class="inline"><button class="btn" onclick="resetPerf(${i})" ${perfChanged(l) ? "" : "disabled"}>${t("Reset")}</button>
      <button class="btn" onclick="perfToAll(${i})" title="${t("Give every line of this chapter this line's Performance settings")}">${t("Use for All Lines")}</button></div></div>`;
}
function setPerf(i, k, v, focus) {  // a value equal to the default is stored as none, so a later change of the default reaches it
  const l = lines()[i], d = DEF()[k];
  const plain = k in PLAIN_VAL ? PLAIN_VAL[k] : null;
  const nv = v == null || Math.abs(v - d) < 1e-6 ? plain : Math.round(v * 100) / 100;
  if ((l[k] ?? plain) === nv) return renderInspector();
  l[k] = nv; l.res = null; render();
  if (focus) $(focus)?.focus();  // the inspector was drawn again: keep the keyboard on the slider
}
function reachedText(x) {  // what the measured takes reached, against the targets
  const one = (m, label) => !m ? "" : `<li>${label ? `<span>${esc(label)}</span>` : ""}<span class="num">${t("pitch {pitch}", {pitch: m.pitch == null ? "?" : fmtPitch(m.pitch)})}${m.pitch_target != null ? " " + t("(target {v})", {v: fmtPitch(m.pitch_target)}) : ""}`
    + ` · ${fmtDb(m.volume)}${m.volume_target != null ? " " + t("(target {v})", {v: fmtDb(m.volume_target)}) : ""} · ${m.via === "adapter" ? t("adapter") : t("energy")} ${m.energy >= 0 ? "+" : ""}${m.energy} · ${tn(m.tries, "1 take", "{n} takes")}</span></li>`;
  const list = Array.isArray(x) ? x.map((m, k) => one(m, t("Phrase {n}", {n: k + 1}))).join("") : one(x, "");
  return list ? `<div class="small">${t("Measured against the voice's usual:")}</div><ol class="phr reached">${list}</ol>` : "";
}
function resetPerf(i) { const l = lines()[i]; l.speed = 1; l.gain = 0; l.pitch = null; l.volume = null; l.hold = 1; l.mix = 0.3; l.dstr = null; l.mstr = null; l.res = null; render(); toast(t("Line {n}: default speed, strength, pitch and loudness", {n: i + 1})); }
function perfToAll(i) {  // every Performance setting of this line: speed, strengths, pitch, loudness, hold
  const src = lines()[i], keys = ["speed", "gain", "pitch", "volume", "hold", "dstr", "mstr"];
  const val = (l, k) => l[k] ?? (k in PLAIN_VAL ? PLAIN_VAL[k] : null);
  let n = 0;
  lines().forEach(l => {
    if (keys.every(k => val(l, k) === val(src, k))) return;
    keys.forEach(k => { l[k] = val(src, k); });
    l.res = null; n++;
  });
  render();
  toast(n ? tn(n, "1 line now uses this line's speed, strengths, pitch, loudness and hold", "{n} lines now use this line's speed, strengths, pitch, loudness and hold")
    : t("Every line already uses these settings"));
}

function setMood2(i, m) { const l = lines()[i]; l.mood2 = m || null; l.mix ??= DEF().mix; l.sheet = null; stale(i); render(); }  // a mix set by hand replaces the director's label, as a mood does
function setMood(i, m) { const l = lines()[i]; l.mood = m; if (!hasMood(l) || l.mood2 === m) l.mood2 = null; l.delivery_id = null; l.sheet = null; l.words = ""; l.sound = ""; stale(i); render(); }  // a mood set by hand replaces the director's choice; a clip chosen by hand stays (the mood no longer picks the clip)
function editText(i, t) {
  const l = lines()[i]; l.text = t; l.res = null;
  linesChanged(); updateRow(i); renderInspector();
}
async function gen(i, force) {
  const l = lines()[i];
  if (l.res && !force) return l.res;
  if (l.pending) return l.pending;  // Play All can already be generating this line
  return l.pending = genNow(l, i, force).finally(() => { l.pending = null; });
}
function ttsBody(l) {  // what generates a line: the same request whether the page or a book job (server) makes it
  // Older saved requests can use null for Auto. Rewriting that value changes the recording's key.
  const mood = l.mood || (l.req?.mood === null ? null : "auto");
  return {text: l.text, voice: l.voice, ref_id: l.ref_id || DEFAULT_REF[l.voice] || null, mood, delivery_id: fact("delivery") ? l.delivery_id || null : null,
          ...(l.support_ref_id ? {ref_id: l.ref_id || null, support_ref_id: l.support_ref_id} : {}),
          speed: l.speed ?? 1, delivery_strength: l.delivery_id ? l.dstr ?? null : null, mood_strength: l.mstr ?? null, gain_db: l.gain ?? 0,
          mood2: mixed(l) ? l.mood2 : null, mood_mix: mixed(l) ? l.mix ?? 0.3 : 0,
          pitch: l.pitch ?? null, volume: l.volume ?? null, hold: l.hold ?? 1, words: vox() ? l.words || null : null, take: fact("takes") ? l.take || 0 : 0,
          sound: INFO && (INFO.sounds || []).length ? l.sound || "none" : "none"};
}
async function genNow(l, i, force) {
  if (MODE === "book" && bookJobHere()) { toast(t("This chapter is being generated in the background: pause it first to make a line yourself"), 4000); return l.res; }
  l.busy = true; l.job = `${Date.now()}_${i}`; render(); watchProgress();
  try {
    // Autosave can run during synthesis. Keep the current take number with its audio.
    const receive = takeReceiver(l);
    const request = force && fact("takes") && l.res ? {...l, take: (l.take || 0) + 1} : l;
    const result = await requestTake(request);
    if (receive(result, request.take) && force && result.cached) toast(t("Same text and reference: identical result (pick another clip to vary it)"));
  } catch (e) {
    if (e.raw === "cancelled") toast(t("Stopped")); else { GEN_ERR = e.message; toast(t("Generation failed: {err}", {err: e.message}), 5000); }
  }
  l.busy = false; l.job = null; render(); return l.res;
}
function requestTake(l) {
  return api("/api/tts", {...ttsBody(l), job: l.job, replaces: tookPlaceOf(l)});
}
// A line can be edited, recast or given new reference clips while a request is running.
function takeReceiver(l) {
  const previous = l.res, speech = INFO.speech, request = JSON.stringify(ttsBody(l));
  return (result, take) => {
    if (!result?.path || l.res !== previous || INFO.speech !== speech || JSON.stringify(ttsBody(l)) !== request) return false;
    if (take != null) l.take = take;
    l.res = result; l.was = result.path; l.failed = null; l.check = null;
    return true;
  };
}
const tookPlaceOf = l => (l.res && l.res.path) || l.was || null;  // the take the line has or had last: the studio's own record of takes (on this computer) notes that the new one replaces it
const batchSize = () => (fact("batch") && INFO.batch) || 1;  // a model with a batch option: Batch under Models (lines made at once); other models one at a time
function genGroup(idx) {  // several lines in one request (they share the model's steps); one promise per line, as gen() gives
  const L = lines(), todo = idx.filter(i => !L[i].res && !L[i].pending && L[i].text.trim());
  if (todo.length < 2 || (MODE === "book" && bookJobHere())) return idx.map(i => gen(i));
  const job = `${Date.now()}_${todo[0]}-${todo[todo.length - 1]}`;
  const waiting = todo.map(i => ({line: L[i], receive: takeReceiver(L[i])}));
  waiting.forEach(({line}) => { line.busy = true; line.job = job; });
  render(); watchProgress();
  const all = api("/api/tts_many", {lines: todo.map(i => ({...ttsBody(L[i]), replaces: tookPlaceOf(L[i])})), job}).then(r => {
    waiting.forEach(({receive}, k) => receive(r.lines[k]));
  }, e => { if (e.raw === "cancelled") toast(t("Stopped")); else { GEN_ERR = e.message; toast(t("Generation failed: {err}", {err: e.message}), 5000); } })
    .finally(() => { waiting.forEach(({line}) => { line.busy = false; line.job = null; line.pending = null; }); render(); });
  waiting.forEach(({line}) => { line.pending = all.then(() => line.res); });
  return idx.map(i => L[i].pending || gen(i));
}
// ---- progress of the line being generated, stop, and the model's memory
let WATCH = null, STATUS = null;
function showStatus(s) {
  if (!s) return;
  STATUS = s;
  const gb = s.gpu_mb ? ` · ${(s.gpu_mb / 1024).toFixed(1)} GB` : "";  // what the GPU driver holds for the speech model
  const state = s.loaded ? `<span class="on">● ${t("loaded")}${gb}</span>` : t("not loaded");
  setHtml($("model"), `${esc(INFO.engine)}${INFO.version ? " " + esc(INFO.version) : ""} · ${state}`);  // polled: only a change is drawn
  setHtml($("mstatus"), `${esc(INFO.engine)}${INFO.version ? " " + esc(INFO.version) : ""} (${esc(INFO.model)}): ${state}`);
  $("unload").disabled = $("unload2").disabled = !s.loaded || s.busy;
}
// The server explicitly identifies observations, estimates and unknown work. Legacy frac is not a measurement.
const stageWork = p => studioUI.views.stageProgress(p, LANG);
function workBar(p, label) {
  const {value, text} = stageWork(p);
  const attr = value == null ? "" : ` aria-valuenow="${Math.floor(value * 100)}" aria-valuetext="${esc(text)}"`;
  return `<span class="bar work-bar" role="progressbar" aria-label="${esc(label || t("Working…"))}"${attr}><i style="width:${(value || 0) * 100}%"></i></span>`;
}
function workLabel(p) {
  return [ts(p.stage || t("Working…")), stageWork(p.progress).text, t("{n} s elapsed", {n: Math.floor(p.elapsed_s || 0)})].filter(Boolean).join(" · ");
}
async function pollProgress() {
  let r; try { r = await api("/api/progress"); } catch (e) { return; }
  showStatus(r.status);
  const p = r.progress; if (!p) return;
  LINES[MODE].forEach((l, i) => {
    if (!l.busy) return;
    const el = $("st" + i); if (!el) return;
    const mine = l.job === p.job;
    const label = mine ? workLabel(p) : t("waiting…");
    el.innerHTML = `<span class="spin"></span>` + esc(label);
    el._h = null;
    const pb = $("pb" + i);
    if (pb) setHtml(pb, mine ? workBar(p.progress, label) : "");
    if (mine && !BUSY) $("progtxt").textContent = t("Line {n} · {stage}", {n: i + 1, stage: label});
  });
}
function watchProgress() {
  if (WATCH) return;
  WATCH = setInterval(async () => {
    await pollProgress();
    if (!Object.values(LINES).some(L => L.some(l => l.busy))) { clearInterval(WATCH); WATCH = null; if (!BUSY) $("progtxt").textContent = ""; pollProgress(); }
  }, 500);
}
async function cancelGen() { STOP = true; try { await api("/api/cancel", {}); } catch (e) { toast(t("Stop failed: {err}", {err: e.message}), 4000); } }
function roleOptions(role, director) {
  const rows = role.options.map(o => {
    const same = o.kind === "folder" && o.id === director.current;
    const label = role.options.some(x => x.id !== o.id && x.label === o.label) ? o.label + " · " + o.id : o.label;
    return new Option(label, (same ? "folder:" : "") + o.id, false, !role.follows && o.id === role.current);
  });
  const name = director.options.find(x => x.id === director.current)?.label;
  rows.unshift(new Option(t("Follow Director") + (name ? " · " + name : ""), "", false, role.follows));
  return rows;
}
async function loadModels() {
  let m; try { m = await api("/api/models"); } catch (e) { return; }
  for (const key of ["assistant", "reviewer"]) {
    if (m[key]) $("m-" + key).replaceChildren(...roleOptions(m[key], m.llm));
  }
  const listening = m.reviewer?.options.find(x => x.id === m.reviewer.current)?.audio;
  $("m-review-help").textContent = listening ? t("Reviews evidence and listens to audio.") : t("Reviews measured checks only. No audio input.");
  const sp = $("m-speech"), ll = $("m-llm");
  sp.innerHTML = m.speech.options.map(o => `<option value="${esc(o.id)}" ${o.id === m.speech.current ? "selected" : ""} ${o.available ? "" : "disabled"}>${esc(o.label)}${o.available ? "" : " " + t("(not installed)")}</option>`).join("");
  ll.innerHTML = m.llm.options.map(o => `<option value="${esc(o.id)}" ${o.id === m.llm.current ? "selected" : ""}>${esc(o.label)}${o.loaded ? " · " + t("loaded") : ""}</option>`).join("")
    || `<option value="" disabled selected>${esc(t("None yet: Manage Models…"))}</option>`;
}
async function refreshSpeech() {
  Object.values(LINES).forEach(L => L.forEach(l => { l.res = null; }));
  INFO = await api("/api/info"); showStatus(INFO.status); showDirectMode(); render();
}
async function pickModel(kind, value) {
  try {
    await api("/api/model", {[kind]: value});
    if (kind === "speech") {  // other model, other audio: every line is generated again on demand
      await refreshSpeech();
      renderPlugins();
      const name = `${INFO.engine}${INFO.version ? " " + INFO.version : ""}`;  // as the header names it
      toast(t("Speech model: {name}. It loads on the next line (about a minute).", {name: vox() ? t("{model} (directed by the director's words)", {model: name}) : name}), 4000);
    } else toast(t("Model saved. It loads on next use."), 2500);
  } catch (e) { toast(t("Could not switch: {err}", {err: e.message}), 5000); }
  loadModels();
}
async function unloadModels() {
  $("unload").disabled = $("unload2").disabled = true;
  try { const r = await api("/api/unload", {}); showStatus(r.status); toast(t("Models unloaded; the speech model loads again on the next line (about a minute)"), 4000); loadModels(); }
  catch (e) { toast(t("Unload failed: {err}", {err: e.message}), 4000); }
}
