// ---- voice banks: after any change of the bank or its voices, lines whose voice is gone go to the narrator
async function bankChanged(message) {
  INFO = await api("/api/info"); DEFAULT_REF = {};
  await loadSample();
  const have = new Set(INFO.voices.map(v => v.name));
  LINES.own.forEach(l => { if (!have.has(l.voice)) { l.voice = INFO.narrator || ""; } resetLineClips(l); l.sheet = null; });
  renderCast(); render(); if (message) toast(message, 4000);
}
async function bankCall(run, message) {
  try { const r = await run(); await bankChanged(typeof message === "function" ? message(r) : message); }
  catch (e) { toast(e.message, 5000); renderBank(); }
}
const useBank = name => bankCall(() => api("/api/bank", {name}), t("Voice bank: {name}", {name: name === INFO.bank.default ? t("Audiobook") : name}));
const newBank = name => bankCall(() => api("/api/banks", {name}), t("New bank {name}: add a voice to begin", {name}));
const restoreVoices = () => bankCall(() => api("/api/bank/restore", {}), r => t("Restored {names}", {names: tj(r.restored.map(voiceName))}));
const setNarrator = voice => bankCall(() => api("/api/bank/narrator", {voice}), t("{name} reads the narration", {name: voice}));
async function deleteBank(name) {
  await bankCall(async () => { const r = await fetch("/api/banks/" + encodeURIComponent(name), {method: "DELETE"}); if (!r.ok) throw srvError((await r.json().catch(() => ({}))).detail, r.statusText); }, t("Deleted the bank {name}", {name}));
}
async function loadBankFile(file) {
  await bankCall(async () => { const fd = new FormData(); fd.append("file", file);
    const r = await fetch("/api/banks/import", {method: "POST", body: fd}), j = await r.json().catch(() => ({})); if (!r.ok) throw srvError(j.detail, r.statusText); return j; },
    r => t("Loaded the bank {name}", {name: r.bank.current}) + (r.unstated ? " · " + tn(r.unstated, "1 voice: on what basis it is used is not stated", "{n} voices: on what basis they are used is not stated") : ""));
}
const NEW_VOICE = () => `<hr><option value="+record">${t("Record a New Voice…")}</option><option value="+files">${t("New Voice from Files…")}</option>`
  + (INFO.design_offered ? `<option value="+design">${t("Design a Voice…")}</option>` : "");
function voiceOptions(sel, more = true) {
  return (INFO.voices.some(v => v.name === sel) ? "" : `<option value="" selected disabled>${t("no voice")}</option>`)
    + INFO.voices.map(v => `<option value="${esc(v.name)}" ${v.name === sel ? "selected" : ""}>${esc(voiceName(v.name))}${v.name === INFO.narrator && v.name !== "NARRATOR" ? " " + t("(narrator)") : ""}</option>`).join("") + (more ? NEW_VOICE() : "");
}
function moodOptions(sel, sheet) {  // a directed line: its delivery clip sets the mood, so the menu says that; choosing a mood replaces the direction
  return (sheet ? `<option value="" selected disabled>${esc(t("directed: {how}", {how: isW(sheet) ? sheet.words || t("usual") : sheetMood(sheet)}))}</option><hr>` : "")
    + ["auto", ...INFO.moods].map(m => `<option value="${esc(m)}" ${!sheet && m === sel ? "selected" : ""}>${esc(ml(m))}</option>`).join("");
}
const hasMood = l => !!l.mood && !["auto", "neutral"].includes(l.mood);
// what the model's manifest says at the mood ([op.notes] mood; VoxCPM2: measured, it rarely follows a mood in words)
const moodHint = l => modelNote("mood") && hasMood(l) && !l.delivery_id ? `<div class="small" style="line-height:1.45">${rich(modelNote("mood"))}</div>` : "";
const canMix = l => fact("mix") && hasMood(l) && !l.delivery_id;  // a second mood needs a first, and a delivery clip sets the mood by itself; a model told a mood in words (VoxCPM2, Drama 3) has no second mood
const mixTitle = l => l.delivery_id ? t("The delivery clip sets this line's mood.") : !hasMood(l) ? t("Choose a mood first: a second mood is mixed into it.")
  : t("A second mood mixed into the first, for a delivery between two emotions (sad and fearful, happy and surprised). Set the balance under Performance.");
function mood2Options(l) {
  const cur = canMix(l) ? l.mood2 || "" : "";
  return `<option value="" ${cur ? "" : "selected"}>${t("None")}</option>` + INFO.moods.filter(m => m !== "neutral" && m !== l.mood).map(m => `<option value="${esc(m)}" ${m === cur ? "selected" : ""}>${esc(ml(m))}</option>`).join("");
}
const moodTitle = l => dsheet(l) ? t("Mood: set by the director's delivery clip. Choose a mood to replace the direction.") : t("Mood: auto follows the reference clip; any other is asked of the model");
