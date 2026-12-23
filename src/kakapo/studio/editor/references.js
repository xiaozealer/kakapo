// ---- the reference clips of a voice (a sheet)
let REFS_VOICE = null;  // the voice whose clips the clip sheet shows
async function openRefs(voice, i) {
  if (await fillRefs(voice, i)) { openSheet("refsheet"); markSources(); }
}
let REFS_I = null;  // the line the clip sheet chooses for (null: the voice's default clip)
let REFS_LINE = null;
// Auditioning is separate from useRef: no default, selection, saved take or
// preference changes. The modal owns its players and a short-lived test line.
function auditionVoice(voice, i, ref) {
  const actor = INFO.voices.find(v => v.name === voice);
  const line = i == null ? null : lines()[i];
  if (!actor || !ref?.id || !INFO.can_audition || (line && line.voice !== voice)) return;
  const request = {bank: INFO.bank.current, voice, ref_id: ref.id, plugin: INFO.facts.plugin};
  const ch = line && abBook();
  if (ch && line.id && line.res && abChapterShown())
    request.context = {book: ch.book.id, chapter: ch.chapter.n, line: line.id};
  if (line?.ref_id === ref.id && line.support_ref_id) request.support_ref_id = line.support_ref_id;
  pauseForReview();
  if (pjShown()) { pjPause(); pjAuditionStop(); }
  studioUI.views.audition({
    title: voiceName(voice), model: INFO.engine, line: line?.text, reference: ref,
    basis: actor.rights?.basis || "unknown", basisLabel: basis => voiceBasis({basis}),
    brief: actor.designed?.description, breeze: ref.made === "breeze-tts-2" || actor.designed?.model === "breeze-tts-2",
    advice: reviewAdvice, preview: text => api("/api/voices/audition", {...request, text})
  });
}
function resetLineClips(l) {
  l.ref_id = null; delete l.support_ref_id;
  l.res = null; l.delivery_id = null;
}
function showSecondClip(line, refs, primary) {
  const panel = $("mpair"), select = $("msupport");
  const enabled = line && INFO.facts?.reference_pair && INFO.ref_clips >= 2
    && refs.length >= 2 && refs.some(r => r.id === primary);
  panel.hidden = !(enabled || line?.support_ref_id);
  select.replaceChildren(); select.onchange = null;
  if (panel.hidden) return;
  select.add(new Option(t("Automatic extra clips"), ""));
  if (enabled) for (const r of refs) {
    if (r.id === primary) continue;
    select.add(new Option(`${ml(r.emotion || "neutral")} · ${r.text || r.id} · ${t("{n} s", {n: r.dur})}`, r.id));
  }
  const active = line.support_ref_id;
  const stale = active && !Array.from(select.options).some(option => option.value === active);
  if (stale) {
    const missing = new Option(t("Unavailable"), active);
    missing.disabled = true; select.add(missing);
  }
  select.value = active || "";
  $("mpairhelp").textContent = stale ? t("Clear or replace the unavailable pair before generating.")
    : t("Choose a second performance to use just these two clips. The voice default stays the same.");
  select.onchange = () => {
    if (line !== REFS_LINE || line !== lines()[REFS_I] || line.voice !== REFS_VOICE || line.busy) {
      select.value = active || "";
      return toast(t("Reopen the clips when this line is ready."));
    }
    if (select.value) {
      line.ref_id = primary;
      line.support_ref_id = select.value;
    } else delete line.support_ref_id;
    line.res = null;
    $("refsheet").close(); render();
  };
}
async function fillRefs(voice, i) {
  REFS_VOICE = voice; REFS_I = i;
  const line = REFS_LINE = i == null ? null : lines()[i];
  let refs, gone; try { [refs, gone] = await Promise.all([api("/api/refs?voice=" + encodeURIComponent(voice)), api("/api/refs?removed=true&voice=" + encodeURIComponent(voice))]); }
  catch (e) { toast(e.message, 4000); return false; }
  if (REFS_VOICE !== voice || REFS_I !== i || REFS_LINE !== line || (i != null && (!line || line !== lines()[i] || line.voice !== voice))) return false;
  $("managerefs").hidden = i != null;
  $("managerefs").textContent = t("Manage References…");
  const standing = (INFO.voices.find(v => v.name === voice) || {}).default_ref;
  const cur = line?.ref_id || line?.res?.ref_id || DEFAULT_REF[voice] || standing;
  showSecondClip(line, refs, cur);
  $("mtitle").textContent = `${voiceName(voice)} · ${tn(refs.length, "1 reference clip", "{n} reference clips")}`;
  $("mhelp").textContent = i == null ? t("Set the default clip this voice uses for every line (lines can still override it).") : t("Choose the clip for line {n}. The model copies its timbre, mood and pace.", {n: i + 1});
  presetRow(voice);
  $("mrec").title = t("Record more of {name}: the takes are cut into clips and added to this voice", {name: voiceName(voice)});
  $("mfiles").title = t("Add recordings of {name}: they are cut into clips and added to this voice", {name: voiceName(voice)});
  $("mlist").innerHTML = refs.map(r => `<li class="ref ${r.id === cur ? "sel" : ""}">
    <span class="chk">${r.id === cur ? ic("check") : ""}</span>
    <button class="ib play" aria-label="${t("Play this clip")}" data-src="${esc(r.url)}" onclick="playUrl(${q(r.url)})">${ic("play")}</button>
    <div class="t"><div><span class="mood">${esc(ml(r.emotion || "neutral"))}</span>${esc(r.text)}</div><div>${t("{n} s", {n: r.dur})} · ${r.made ? esc(t("made by {model}", {model: "Breeze TTS 2"})) : esc(r.ep || r.src || "")}${r.own_sim ? " · " + t("typicality {v}", {v: r.own_sim.toFixed(2)}) : ""}</div></div>
    ${INFO.can_audition ? `<button class="tb audition" title="${t("Audition voice")}" aria-label="${t("Audition voice")}">${ic("ear")}<span>${t("Audition voice")}</span></button>` : ""}
    <button class="btn" ${r.id === cur ? "disabled" : ""} onclick="useRef(${q(voice)}, ${i}, ${q(r.id)})">${r.id === cur ? t("In Use") : t("Use")}</button>
    ${refs.length > 1 ? `<button class="ib rm" aria-label="${esc(t("Remove this clip"))}" title="${esc(t("Take this clip out of {name}: it is no longer used, and can be restored", {name: voiceName(voice)}))}" data-text="${esc(r.text)}" onclick="removeRef(this, ${q(voice)}, ${q(r.id)})">${ic("trash")}</button>` : ""}</li>`).join("") || `<li class="empty"><p>${t("No clips")}</p></li>`;
  $("mlist").querySelectorAll(".audition").forEach((button, k) => {
    button.onclick = () => auditionVoice(voice, i, refs[k]);
  });
  if (gone.length) $("mlist").insertAdjacentHTML("beforeend", `<li class="ref gone"><span class="t">${esc(tn(gone.length, "1 clip removed from {name}", "{n} clips removed from {name}", {name: voiceName(voice)}))}</span>
    <button class="btn" onclick="restoreRefs(${q(voice)}, null)">${t("Restore")}</button></li>`);
  const vi = INFO.voices.find(v => v.name === voice) || {};
  $("mmoods").hidden = !INFO.design_offered;
  fillRights(voice);
  $("mmoods").title = t("Make clips of {name} in the moods it has too few clips of, so lines with a mood are spoken from one (Breeze TTS 2)", {name: voiceName(voice)});
  return true;
}
// a speech model that speaks in voices of its own (facts `presets`): which one this voice speaks in, chosen here and
// kept with the bank for that model; its clips stay for the models that copy a voice
const ownVoices = () => (INFO.facts || {}).presets || [];
const presetLabel = id => { const x = ownVoices().find(p => p.id === id); return x ? x.label : id; };
function presetRow(voice) {
  const own = ownVoices(), v = INFO.voices.find(x => x.name === voice) || {};
  $("mpreset").hidden = !own.length; if (!own.length) return;
  if (REFS_I == null) $("mhelp").textContent = t("{model} speaks in voices of its own: {name} speaks in the one chosen here. The clips below are kept for the models that copy a voice.", {model: INFO.engine, name: voiceName(voice)});
  $("mpreset").innerHTML = `<div class="lbl-top"><label for="mpresetsel">${esc(t("Speaks as"))}</label></div>
    <div class="inline"><select class="field" id="mpresetsel" style="flex:1" onchange="setPreset(${q(voice)}, this.value)">${own.map(x =>
      `<option value="${esc(x.id)}"${x.id === v.preset ? " selected" : ""}>${esc(x.label)}${x.gender === "female" ? " · " + esc(t("female")) : x.gender === "male" ? " · " + esc(t("male")) : ""}</option>`).join("")}</select>
    <button class="btn" id="mpresethear" onclick="hearPreset(${q(voice)})">${ic("play")}${esc(t("Hear It"))}</button></div>`;
}
async function setPreset(voice, preset) {  // the voice's lines are made again in it (Generate makes them)
  let r; try { r = await api("/api/voice/preset", {voice, preset}); } catch (e) { presetRow(voice); return toast(t("Could not change the voice: {err}", {err: e.message}), 6000); }
  INFO.voices.forEach(v => { v.preset = (r.presets || {})[v.name] ?? v.preset; });
  lines().forEach(l => { if (l.voice === voice) l.res = null; });
  renderCast(); render();
  toast(t("{name} now speaks as {voice}", {name: voiceName(voice), voice: presetLabel(preset)}));
}
async function hearPreset(voice) {  // a line of the chapter in this voice, or a sentence of its own
  const b = $("mpresethear"), l = lines().find(x => x.voice === voice && (x.text || "").trim());
  b.disabled = true; b.innerHTML = `<span class="spin"></span>${esc(t("Hear It"))}`;
  try { const r = await api("/api/tts", {text: l ? l.text.slice(0, 160) : "Hello. This is how I sound in this chapter.", voice}); playUrl(r.url); }
  catch (e) { toast(t("Could not make it: {err}", {err: e.message}), 6000); }
  b.disabled = false; b.innerHTML = `${ic("play")}${esc(t("Hear It"))}`;
}
function afterClips(voice, r) {  // the voice's default clip after a clip went or came back
  const v = INFO.voices.find(x => x.name === voice); if (v) { v.default_ref = r.default_ref; v.refs = r.clips; }
  renderCast();
}
async function removeRef(btn, voice, id) {  // a clip that sounds wrong: out of the voice at once, Undo in its place
  let r; try { r = await api("/api/refs/remove", {voice, ref_id: id}); } catch (e) { return toast(t("Could not remove the clip: {err}", {err: e.message}), 6000); }
  if (DEFAULT_REF[voice] === id) delete DEFAULT_REF[voice];
  let n = 0;
  Object.values(LINES).forEach(L => (L || []).forEach(l => {
    if (l.voice !== voice) return;
    if (l.support_ref_id === id || l.ref_id === id) delete l.support_ref_id;
    if (l.ref_id === id) l.ref_id = null;
    if (l.res && (l.res.ref_id === id || l.res.more_refs?.some(ref => ref.id === id))) { l.res = null; n++; }
  }));
  afterClips(voice, r); render();
  if (REFS_VOICE === voice && REFS_LINE) {
    const select = $("msupport");
    for (const option of Array.from(select.options)) if (option.value === id) option.remove();
    if (btn.closest("li").classList.contains("sel") || r.clips < 2) $("mpair").hidden = true;
    select.value = REFS_LINE.support_ref_id || "";
  }
  const li = btn.closest("li"), text = btn.dataset.text || "";
  li.className = "ref gone";
  li.innerHTML = `<span class="t">${esc(t("Removed"))}<q>${esc(text)}</q></span><button class="btn" onclick="restoreRefs(${q(voice)}, ${q(id)})">${t("Undo")}</button>`;
  $("mtitle").textContent = `${voiceName(voice)} · ${tn(r.clips, "1 reference clip", "{n} reference clips")}`;
  if (r.clips <= 1) $("mlist").querySelectorAll(".rm").forEach(b => b.remove());
  toast(n ? tn(n, "Removed the clip: 1 line made from it will be made again", "Removed the clip: {n} lines made from it will be made again") : t("Removed the clip"), 4000);
}
async function restoreRefs(voice, id) {
  let r; try { r = await api("/api/refs/restore", {voice, ref_id: id}); } catch (e) { return toast(e.message, 5000); }
  afterClips(voice, r);
  if (REFS_VOICE === voice && $("refsheet").open) fillRefs(voice, REFS_I);
  toast(tn(r.restored.length, "Restored 1 clip", "Restored {n} clips"));
}
$("mmoods").onclick = () => makeMoods(REFS_VOICE);
async function makeMoods(voice) {
  const name = voiceName(voice);
  if (!await needModels(["breeze-tts-2", "recognition", "emotion"], t("Making mood clips"))) return openRefs(voice, null);
  if (!await ask(t("Make mood clips of {name}?", {name}),
      t("Breeze TTS 2 makes up to three clips of {name} for each mood it has fewer than two clips of, from its default clip (a few minutes). Lines with that mood are then spoken from them. A clip is kept only when it still sounds like {name}, but it is an imitation: listen to them. Audio made from them falls under Breeze TTS 2's research and non-commercial licence.", {name}),
      t("Make Clips"))) return openRefs(voice, null);
  openRefs(voice, null); $("mmoods").disabled = true;
  try {
    const j = await api("/api/voices/moods", {voice});
    let s;
    do {
      await new Promise(res => setTimeout(res, 1500));
      s = await api("/api/voices/upload/" + j.job);
      if (REFS_VOICE === voice) { $("mprog").hidden = false; $("mprog").innerHTML = dsProgressHtml(s, voice); }
    } while (s.state === "running");
    if (s.state === "failed") throw srvError(s.error);
    INFO = await api("/api/info"); renderCast();
    const made = Object.entries(s.made || {}).map(([m, n]) => `${ml(m)} ${n}`), own = Object.keys(s.kept_own || {}).map(ml);
    toast(made.length ? t("Made mood clips of {name}: {moods}", {name, moods: made.join(", ")}) + (own.length ? " · " + t("its own clips kept for {moods}", {moods: tj(own)}) : "")
      : own.length >= 6 ? t("{name} already has its own clips of every mood", {name}) : t("No mood clip of {name} passed the checks", {name}), 8000);
    $("mprog").hidden = true; openRefs(voice, null);
  } catch (err) { toast(t("Could not make mood clips: {err}", {err: err.message}), 8000); $("mprog").hidden = true; openRefs(voice, null); }
  $("mmoods").disabled = false;
}
async function useRef(voice, i, id) {
  if (i == null) {  // the voice's default clip is kept with the bank, so it is still chosen after a reload
    try { await api("/api/voice/standing", {voice, ref_id: id}); } catch (e) { return toast(e.message, 5000); }
    const v = INFO.voices.find(x => x.name === voice); if (v) v.default_ref = id;
    DEFAULT_REF[voice] = id; lines().forEach(l => { if (l.voice === voice && !l.ref_id) l.res = null; });
    toast(t("Default clip set for {name}", {name: voiceName(voice)}));
  } else {
    const line = lines()[i];
    if (!line || line !== REFS_LINE || line.voice !== voice || line.busy) return toast(t("Reopen the clips when this line is ready."));
    line.ref_id = id; delete line.support_ref_id; line.res = null;
  }
  $("refsheet").close(); render();
}
