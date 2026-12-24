// ---- Projects: tracks of clips on one timeline (speech, music, effects), kept by the server's projects API
// (docs/design/CONTRACTS.md §5). The view is drawn from the project as last read; every change is sent as it is made and
// the project is read again. Playback is in the page (Web Audio), from each clip's chosen take. A server without the
// projects routes answers 404, and the Projects section then stays hidden.
const PJ = {list: null, listErr: null, id: null, p: null, err: null, sel: null, zoom: 1, pps: 40, t: 0, playing: false, gen: 0,
  ctx: null, nodes: [], t0: 0, at: 0, raf: 0, busy: "", importErr: null, caps: undefined, aud: null, audio: null, drag: false, watch: 0,
  job: null, intents: undefined, plugs: null};  // job: the plan being followed; intents: null when the server has none (404)
const PJ_HEAD = 208;  // the track headers' width in px (--pj-head)
const PJ_ACCEPT = "audio/*,video/*,.m4a,.m4b,.mp3,.wav,.flac,.ogg,.aac,.opus,.mp4,.mov,.mkv,.webm";
const PJ_BUF = {}, PJ_PEAKS = {}, PJ_PEAKS_V = {}, PJ_ART = {}, PJ_ART_V = {};  // artifact key -> decoded audio, peaks, record (promise / value)
const pjShown = () => document.body.classList.contains("projmode");
async function pjApi(method, url, body) {  // JSON both ways; an error carries the server's sentence and its status
  const o = {method};
  if (body !== undefined) { o.headers = {"Content-Type": "application/json"}; o.body = JSON.stringify(body); }
  const request = fetch(url, o);
  if (globalThis.kakapoDesktop && method !== "GET") {
    const acknowledged = request.then(response => response.ok, () => false);
    desktopWrites.add(acknowledged);
    acknowledged.then(() => desktopWrites.delete(acknowledged));
  }
  const r = await request;
  if (!r.ok) { const j = await r.json().catch(() => ({})), e = srvError(j.detail, r.statusText); e.status = r.status; e.body = j; throw e; }
  return r.json();
}
const loc = o => o == null ? "" : typeof o === "string" ? o : o[LANG] || o.en || "";  // what the server words in both languages ({en, zh})
const pjUrl = (rest = "") => `/api/projects/${encodeURIComponent(PJ.id)}${rest}`;
const artUrl = (key, rest = "") => `/api/artifacts/${encodeURIComponent(key)}${rest}`;
const pjTracks = () => (PJ.p && PJ.p.tracks) || [];
const pjClips = () => (PJ.p && PJ.p.clips) || {};
const pjClip = id => pjClips()[id];
// Keep IDs as option values. Add context when identical labels would hide the choice.
function pjChoiceName(items, item) {
  const name = item.name || item.id;
  return items.some(other => other.id !== item.id && (other.name || other.id) === name) ? name + " · " + item.id : name;
}
const pjTrackOf = c => pjTracks().find(x => x.id === c.track);
const pjAll = () => pjTracks().some(x => x.hidden);  // read for the Projects view, with the tracks the strip is not shown
const pjLocked = tr => !!(tr && tr.locked);  // a track another part of the studio keeps (a chapter's lines): seen and heard here, changed there
const pjTake = c => c && c.takes && c.takes.length ? c.takes[Math.max(0, Math.min(c.chosen || 0, c.takes.length - 1))] : null;
const pjStart = c => +(c.start_s ?? (c.placement && c.placement.start_s) ?? 0);
const pjTrim = c => +((c.trim && c.trim.start_s) || 0);
const pjFull = c => { const k = pjTake(c), a = k && (PJ_ART_V[k] || PJ_PEAKS_V[k]); return a && a.dur ? +a.dur : Infinity; };  // the chosen take's whole length
const pjDur = c => {  // the length heard: the server's dur_s, else the take's length within the trim
  if (c.dur_s != null) return +c.dur_s;
  const full = pjFull(c), end = c.trim && c.trim.end_s != null ? +c.trim.end_s : full;
  return Number.isFinite(end) ? Math.max(0, end - pjTrim(c)) : 0;
};
const pjTotal = () => Math.max(0, +(PJ.p && PJ.p.duration_s) || 0, ...Object.values(pjClips()).map(c => pjStart(c) + pjDur(c)));
const dbGain = db => Math.pow(10, (+db || 0) / 20);
const pjKind = k => ({dialogue: t("Speech"), music: t("Music"), effects: t("Effects"), reference: t("Reference")}[k] || k || "");
const r3 = x => Math.round(x * 1000) / 1000;
const r1 = x => Math.round(x * 10) / 10;  // a time from a click: no finer than a click can place it
// ---- the sidebar: the list of projects
async function loadProjects() {
  try { const r = await pjApi("GET", "/api/projects"); PJ.list = Array.isArray(r) ? r : (r && r.projects) || []; PJ.listErr = null; }
  catch (e) {
    if (e.status === 404 || e.status === 405) { PJ.list = null; $("chmore").hidden = true; return renderSide(); }  // this server has no projects yet: books and chapters only
    PJ.list ||= []; PJ.listErr = e.message;
  }
  $("chmore").hidden = false; renderSide(); abChanged(true);  // the strip can show the chapter's Music and Sounds
}
async function newProject(e) {
  e.preventDefault();
  const name = $("newprojname").value.trim(); if (!name) return;
  try {
    const p = await pjApi("POST", "/api/projects", {name, kind: "general"});
    $("newprojsheet").close(); $("newprojname").value = "";
    await loadProjects(); openProject(p.id);
  } catch (err) { toast(t("Could not make the project: {err}", {err: err.message}), 5000); }
}
// ---- the view: opened like Exports; the inspector stays beside it
async function openProject(id, current) {
  const selected = beginNavigation(current);
  // History can point to a removed project. Load it before leaving the
  // current editor and let any newer navigation win during that read.
  const snapshot = current ? await pjApi("GET", "/api/projects/" + encodeURIComponent(id) + "?all=1") : null;
  if (!selected() || (snapshot && snapshot.id !== id)) return;
  exLeave(); stopPlayAll(); PLAYER.pause();
  if (PJ.id !== id) {
    pjPause(); pjAuditionStop(); if (PJ.textFor) pjTextSave();
    Object.assign(PJ, {id, p: null, err: null, sel: null, t: 0, zoom: 1, busy: "", importErr: null}); $("pjtl").scrollLeft = 0;
  }
  document.body.classList.add("projmode");
  ["tab-sample", "tab-own", "tab-exports"].forEach(x => $(x).removeAttribute("aria-current")); renderSide();
  if (narrow()) setSidebar(false);
  renderSide(); pjRender(); renderInspector();
  await pjLoad(snapshot);
}
function pjLeave() {
  if (!pjShown()) return;
  pjPause(); pjAuditionStop();
  document.body.classList.remove("projmode"); renderSide();
}
async function pjLoad(snapshot = null) {
  const id = PJ.id; if (!id) return;
  try {
    const p = snapshot || await pjApi("GET", pjUrl(pjShown() ? "?all=1" : "")); if (id !== PJ.id) return;  // the Projects view: with a chapter's lines (locked)
    if (PJ.p?.edit_revision !== p.edit_revision || PJ.p?.id !== id) PJ.extraClips = [];
    if (PJ.listen && (PJ.p?.edit_revision !== p.edit_revision || !p.clips[PJ.listen])) pjPause();
    PJ.p = p; PJ.err = null;
    if (PJ.sel && !pjClip(PJ.sel)) PJ.sel = null;
    const it = (PJ.list || []).find(x => x.id === id); if (it) { it.name = p.name; it.duration_s = p.duration_s; }
  } catch (e) { if (id !== PJ.id) return; PJ.err = e.message; PJ.p = null; }
  renderSide(); pjRender(); renderInspector();
  if (BOOKCH?.export_url && id === AB.pid && !pjShown()) renderBookHead();
  if (PJ.intents === undefined && PJ.p) pjIntents().then(() => pjRender());  // whether this server offers intents (Add shows when it does)
}
async function pjSend(method, path, body) {  // one change, sent as it is made; then the project is read again
  let r = null;
  try { r = await pjApi(method, pjUrl(path), body); }
  catch (e) { toast(t("Could not save the change: {err}", {err: e.message}), 5000); }
  await pjLoad();
  if (PJ.playing) pjPlay(PJ.t);  // what is heard follows the change
  return r;
}
const pjClipSet = (cid, body) => pjSend("PATCH", "/clips/" + encodeURIComponent(cid), body);
const pjTrack = (tid, body) => pjSend("PATCH", "/tracks/" + encodeURIComponent(tid), body);
async function pjDelClip(cid) {
  const edit = pjTextEdit(cid);
  if (edit) {
    if (edit.error) return toast(edit.error, 5000);
    await pjTextSave(edit);
    if (PJ.id !== edit.pid || pjTextEdit(cid)) return;
  }
  if (PJ.sel === cid) PJ.sel = null;
  await pjSend("DELETE", "/clips/" + encodeURIComponent(cid));
}
async function pjAddTrack(kind, name = pjKind(kind)) {  // named after its kind: Music, then Music 2, …
  const names = new Set(pjTracks().map(x => x.name.toLowerCase()));
  let n = 0;
  while (names.has((n ? `${name} ${n + 1}` : name).toLowerCase())) n++;
  await pjSend("POST", "/tracks", {name: n ? `${name} ${n + 1}` : name, kind, layout: "anchored"});
}
async function pjMoveTrack(tid, index) {  // to that place among the tracks; its grip keeps the focus when it had it
  const i = pjTracks().findIndex(x => x.id === tid), box = document.activeElement?.closest?.(".pj-grip")?.closest(".pj-inner")?.parentElement;
  if (i < 0 || index === i || index < 0 || index >= pjTracks().length) return;
  await pjTrack(tid, {index});
  box?.querySelector(`.pj-row[data-tid="${CSS.escape(tid)}"] .pj-grip`)?.focus();
}
async function pjDelTrack(tid) {
  const tr = pjTracks().find(x => x.id === tid); if (!tr) return;
  const n = Object.values(pjClips()).filter(c => c.track === tid).length;
  if (!await ask(t("Delete the track “{name}”?", {name: tr.name}), n ? tn(n, "Its clip is taken off the timeline too.", "Its {n} clips are taken off the timeline too.") : "", t("Delete"), true)) return;
  await pjSend("DELETE", "/tracks/" + encodeURIComponent(tid));
}
async function pjRename(v) {
  v = v.trim();
  if (!PJ.p || !v || v === PJ.p.name) { $("pjname").value = PJ.p ? PJ.p.name : ""; return; }
  await pjSend("PATCH", "", {name: v});
}
async function pjDelete(pid = PJ.id, expected) {  // the open project (its … menu), or one in the sidebar (its right-click menu, ⌘⌫)
  const open = !!pid && pid === PJ.id, x = open && PJ.p ? PJ.p : (PJ.list || []).find(p => p.id === pid);
  if (!x) return;
  if (!await ask(t("Delete the project “{name}”?", {name: x.name || t("Untitled")}), t("Its tracks and clips are deleted. Exported files are kept."), t("Delete"), true)) return;
  if (expected && (!pjShown() || PJ.id !== pid || PJ.p !== x || PJ.busy || PJ.drag || pjJobHere() || pjUnsavedText())) return toast(t("Try Again"));
  const query = expected ? "?expected=" + encodeURIComponent(expected) : "";
  try { await pjApi("DELETE", `/api/projects/${encodeURIComponent(pid)}` + query); } catch (e) { return toast(t("Could not delete the project: {err}", {err: e.message}), 5000); }
  if (PJ.id === pid) { PJ.id = null; PJ.p = null; PJ.sel = null; setMode(MODE); }  // another one open stays open
  loadProjects();
}
// ---- import: a file chosen or dropped becomes a clip (on a new track unless dropped on one); a video becomes the reference
async function pjImport(files, track, start, expected) {
  const fs = [...files]; if (!fs.length || !PJ.id) return;
  // A batch belongs to the project where it was dropped. Finish importing
  // there if the user navigates away, without selecting clips in another view.
  const pid = PJ.id, destination = pjUrl("/import");
  for (const [k, f] of fs.entries()) {
    if (PJ.id === pid) {
      PJ.busy = fs.length > 1 ? t("Importing {name} ({k} of {n})…", {name: f.name, k: k + 1, n: fs.length}) : t("Importing {name}…", {name: f.name});
      pjRender();
    }
    const fd = new FormData(); fd.append("file", f);
    if (expected) fd.append("expected", expected);
    if (track && !k) fd.append("track", track);
    if (start != null && !k) fd.append("start_s", String(r3(start)));
    try {
      const r = await fetch(destination, {method: "POST", body: fd});
      if (!r.ok) throw srvError((await r.json().catch(() => ({}))).detail, r.statusText);
      const j = await r.json(); if (PJ.id !== pid) continue;
      if (j?.clip?.id) PJ.sel = j.clip.id;
      PJ.importErr = null;
    } catch (e) {
      const message = t("{name} could not be imported: {err}", {name: f.name, err: e.message});
      if (PJ.id === pid) PJ.importErr = message;
      toast(message, 6000);
    }
    if (PJ.id === pid) { PJ.busy = ""; await pjLoad(); }
  }
}
