// ---- the Models sheet: every model is a plugin (GET /api/plugins), drawn as one list in the groups of what they do, each
// row downloaded (set up), stopped and removed through the plugins API; GET /api/setup says only what this computer has
// (uv, the GPU, where models are kept) and which chat model is in use, and POST /api/setup/llm chooses one by its folder
const SETUP = {data: null, queue: [], resume: null, narrate: null};  // queue: the models a step asked for (short ids, or plugin ids), downloaded one after another; resume: {still(), run()}, the work that goes on when they are set up
const TASKS = () => ({speech: t("Speaking"), llm: t("Reading, casting and directing (chat model)"), editing: t("Editing recordings"), designing: t("Designing voices"), listening: t("Listening"), cleaning: t("Cleaning recordings")});
const gb = mb => (mb / 1000).toFixed(mb < 1000 ? 2 : 1) + " GB";
// Navigate to a task or provider. Only the row’s own button starts setup.
let modelPreview = null;  // One assistant turn, bound to one local setup job.
async function openSetup(task, section = "library", plugin, onReady) {
  if (!$("setupsheet").open) studioUI.views.resetModels();
  openSheet("setupsheet");
  studioUI.views.settings(section);
  loadModels();
  await loadSetup(); await loadPlugins(); plugWatch();
  if (plugin) {
    studioUI.views.revealModel(plugin);  // a size choice picks it and folded alternatives open before the row is looked for
    if (onReady && $("setupsheet").open && !PLUG.err) {
      if (plugGet(plugin)?.state?.ready) return onReady();
      const job = PLUG.jobs[plugin];
      modelPreview = {plugin, onReady, job: job?.state === "running" ? job.job : null};
    }
    await new Promise(resolve => requestAnimationFrame(resolve));
    const row = Array.from($("setuplist").querySelectorAll(".setrow[data-plugin]")).find(el => el.dataset.plugin === plugin);
    if (row && $("setupsheet").open) {
      row.tabIndex = -1;
      row.focus({preventScroll: true});
      row.scrollIntoView({block: "center"});
    }
    return;
  }
  const g = task && $("setuplist").querySelector(`.setgroup[data-task="${task}"]`); if (!g) return;
  g.scrollIntoView({block: "start", behavior: "smooth"}); g.classList.add("here"); setTimeout(() => g.classList.remove("here"), 1600);
}
// the links every task shows to its models (task: its kind of work, as the server names it: registry.TASKS): the Models
// sheet at their group, and the model picker for that kind
const modelsLink = (task, label) => `<button type="button" class="linkbtn" onclick="openSetup(${q(task)})">${ic("tune")}${esc(label || t("Models…"))}</button>`;
const findLink = (task, label, onclick) => `<button type="button" class="linkbtn" onclick="${onclick || `findModel(${q(task)})`}">${ic("down")}${esc(label || t("Choose a Model…"))}</button>`;
async function loadSetup() {
  try { SETUP.data = await api("/api/setup"); } catch (e) { SETUP.data = null; $("setupnote").textContent = t("Could not read the models: {err}", {err: e.message}); }
}
const plugOrder = (a, b) => (a.order ?? Infinity) - (b.order ?? Infinity) || String(a.name || a.id).localeCompare(String(b.name || b.id));
function renderSetup() {  // the one list: every plugin in its group, by its order, then by name
  const P = PLUG.data, d = SETUP.data;
  if ($("setupsheet").open) studioUI.views.models();
  if (!P) return;
  if (!SETUP.data) return;  // the foot keeps saying why the models could not be read
  const card = (d.gpus || [])[0];
  const where = d.backend !== "cuda" ? "" : card ? t(" · NVIDIA builds for {gpu}, {vram} GB", {gpu: card.name, vram: card.vram_gb}) : t(" · no NVIDIA GPU found: models run on the CPU, which is slower");
  $("setupnote").textContent = (!d.uv ? t("uv is missing: run scripts/install.sh once to set up environments.") : (d.models_dir || "").replace(/^\/Users\/[^/]+/, "~")) + where;
}
// a step's models: when one is missing, offer to download it in the Models sheet (which shows the progress) rather than
// let the step fetch gigabytes unannounced; true when all are installed. ids: the models' short ids (x.short)
async function needModels(ids, what) {
  let d; try { d = await plugCall("GET", "/api/plugins"); } catch (e) { return true; }
  const xs = (d.plugins || []).filter(x => ids.includes(x.short));
  const miss = xs.filter(x => !(x.state || {}).installed);
  if (!miss.length) return true;
  const names = tj(miss.map(x => x.name)), size = gb(miss.reduce((a, x) => a + ((x.state || {}).download_mb || 0), 0));
  if (!await ask(t("Download {names}?", {names}), t("{what} needs {names}, a {size} download (once). The Models sheet shows the progress; try again when it is done.", {what, names, size}), t("Download"))) return false;
  SETUP.queue = miss.slice(1).map(x => x.short);
  await openSetup(); await plugGo(miss[0].id);
  return false;
}
// what a piece of work needs of the models here (GET /api/needs): when a kind of model is missing, offer the one set-up
// that gets it, never the whole list; true when all of them are set up. resume: {still(), run()}, to go on with the work
// when the set-up is done, while the Models sheet is still open and still() holds
const KIND_WORDS = () => ({speech: t("a speech model"), music: t("a music model"), sfx: t("a sound-effect model")});
// Nothing narrates yet, or the user asked to compare: the choice is theirs, among what runs on this computer (GET
// /api/narrators). resume: as needKinds has it
function chooseNarrator(resume) { studioUI.views.narrator({resume}); }
async function setupNarrator(id, resume) {  // chosen, and its licence accepted: the server makes it the narrator once it is set up
  SETUP.queue = []; SETUP.resume = resume || null; SETUP.narrate = id;
  await openSetup(null, "library", id);
  if (PLUG.jobs[id]?.state !== "running") await plugGo(id);
}
async function needKinds(kinds, what, resume) {
  let r; try { r = await api("/api/needs?kinds=" + encodeURIComponent(kinds.join(","))); } catch (e) { return true; }
  const miss = (r.needs || []).filter(x => !x.ready); if (!miss.length) return true;
  if (miss.some(x => x.kind === "speech")) {  // a narrator is chosen, never picked for the user; then the rest is offered
    const rest = kinds.filter(k => k !== "speech");
    chooseNarrator(!rest.length ? resume : {still: resume ? resume.still : () => true,
      run: async () => { if (await needKinds(rest, what, resume) && resume) resume.run(); }});
    return false;
  }
  const words = tand(miss.map(x => KIND_WORDS()[x.kind] || x.kind)), can = miss.filter(x => x.id);
  if (can.length < miss.length) { findModel(miss.find(x => !x.id).kind, resume); return false; }  // none offered here: choose one
  const names = tand(can.map(x => x.name)), mb = can.reduce((a, x) => a + (x.download_mb || 0), 0), size = gb(mb);
  if (!await ask(t("Set up {names}?", {names}),
    (mb ? t("{what} needs {kinds}, not set up on this computer yet. {names}: a {size} download (once); after that it all runs here.", {what, kinds: words, names, size})
      : t("{what} needs {kinds}, not set up on this computer yet. {names}: already downloaded, so only the set-up is left.", {what, kinds: words, names})) + " "
    + (resume ? t("The Models sheet shows the progress. Leave it open, and the work goes on when it is done.") : t("The Models sheet shows the progress.")), t("Set Up"))) return false;
  SETUP.queue = can.slice(1).map(x => x.id); SETUP.resume = resume || null;
  await openSetup(); await plugGo(can[0].id);
  return false;
}
// the speech model in use is not set up here and another is: the lines are made by that one, `plugin` (just set up)
// before others. true when one is ready. The user's own local server is never picked for them
async function useReadySpeech(plugin) {
  let m; try { m = await api("/api/models"); } catch (e) { return true; }
  const o = m.speech.options; if (o.some(x => x.id === m.speech.current && x.available)) return true;
  const ready = o.filter(x => x.available && !x.server), speech = (plugGet(plugin) || {}).speech;
  const first = ready.find(x => x.id === speech) || ready[0]; if (!first) return false;
  await pickModel("speech", first.id); return true;
}
// the sheets that show a set-up's progress: Models, and the model picker
const setupShown = () => ["setupsheet", "hubsheet"].find(id => $(id).open);
async function setupDone(plugin) {  // everything asked for is set up: a speech model that is here speaks, and the work that waited goes on
  await useReadySpeech(plugin);
  const was = INFO && INFO.speech;
  try {
    INFO = await api("/api/info");
    if (INFO.speech !== was) { await refreshSpeech(); loadModels(); }  // the narrator chosen for this set-up
    renderCast(); render(); renderPlugins();
  } catch (e) { /* the page keeps what it had */ }
  const go = SETUP.resume, sheet = setupShown(); SETUP.resume = null;
  if (go && sheet && go.still()) { $(sheet).close(); go.run(); }
}
// ---- plugins (docs/PLUGINS.md, "Installing a plugin"): every plugin the studio found is a row of the list above, the
// studio's own models included; a set-up is a job whose progress shows in its row. A server without /api/plugins: no list.
const PLUG = {data: null, err: null, jobs: {}, timer: null, disk: null};  // jobs: plugin id -> its set-up job's last status; disk: what the environments take
const OP_WORDS = () => ({speak: t("speaks text"), separate: t("separates a recording into tracks"), enhance: t("cleans up recordings"), transcribe: t("writes down what is said"),
  translate: t("translates"), convert_voice: t("changes the voice in speech or singing"), music: t("makes music"), sfx: t("makes sound effects"), design_voice: t("designs voices"),
  edit_speech: t("edits recordings"), emotion: t("hears the mood of speech"), diarize: t("tells who speaks when"), chat: t("answers in writing"),
  embed_speaker: t("tells voices apart"), score_quality: t("scores how clean speech sounds")});
const plugGet = id => ((PLUG.data || {}).plugins || []).find(x => x.id === id);
const plugBusy = () => Object.values(PLUG.jobs).some(j => j.state === "running");  // one set-up at a time on this page
async function loadPlugins() {
  try { const r = await fetch("/api/plugins"); if (r.status === 404 || r.status === 405) { PLUG.data = null; PLUG.err = null; renderPlugins(); return; }
    if (!r.ok) throw srvError((await r.json().catch(() => ({}))).detail, r.statusText);
    PLUG.data = await r.json(); PLUG.err = null; }
  catch (e) { PLUG.err = e.message; }
  const ended = [];
  ((PLUG.data || {}).plugins || []).forEach(x => {  // a set-up started before the sheet was opened (or the page loaded) shows its progress again
    const s = x.job, j = PLUG.jobs[x.id]; if (!s) return;
    if (!j || j.job !== s.job) PLUG.jobs[x.id] = {...s};
    else if (j && j.job === s.job && j.state === "running" && s.state !== "running") { Object.assign(j, s); ended.push(j); }  // it ended while the sheet was closed
  });
  renderPlugins();
  plugDisk();
  ended.forEach(plugEnded);
}
let diskRequest = 0;
async function plugDisk() {
  const request = ++diskRequest;
  let disk = null;
  try {
    disk = await plugCall("POST", "/api/plugins/disk/maintain");
  } catch (e) { /* disk usage is optional */ }
  if (request === diskRequest) { PLUG.disk = disk; renderPlugins(); }
}
const plugSize = n => gb(n / 1e6);
function plugDiskLine(x) {  // for a plugin you added: what its environment takes, and what removing it gives back
  const d = PLUG.disk, e = d && (d.environments || []).find(it => (it.plugins || []).includes(x.id));
  if (!e || x.source !== "installed" || e.bytes < 1e7) return "";  // under 10 MB there is nothing worth saying
  const others = e.plugins.filter(id => id !== x.id).map(id => (plugGet(id) || {}).name || id);
  if (others.length) return t("Its environment takes {size} on disk and is shared with {names}.", {size: plugSize(e.bytes), names: tj(others)});
  return d.exact ? t("Its environment takes {size} on disk; removing it frees {own}.", {size: plugSize(e.bytes), own: plugSize(e.own)})
    : t("Its environment takes {size}.", {size: plugSize(e.bytes)});
}
// the groups of the Models sheet: the studio's own kinds of work first, then the others plugins bring; a plugin is in
// the group of its kind of work, which the server gives (x.task: registry.TASKS), else under Other models
const PLUG_GROUPS = () => ({music: t("Making music"), sfx: t("Making sound effects"), convert: t("Changing voices"), translate: t("Translating"), other: t("Other models")});
const GROUPS = () => ({...TASKS(), ...PLUG_GROUPS()});
const plugGroup = x => x.task && x.task in GROUPS() ? x.task : "other";
// a model that runs somewhere else is listed once work/remote.json gives its service: until then it does nothing here
const plugListed = x => !((x.state || {}).remote && !x.state.remote.set_up);
function renderPlugins() {  // the list, and under it: what could not be loaded, and the disk space
  const d = PLUG.data;
  $("hubbtn").hidden = !d && !PLUG.err;
  renderSetup(); hubRender();
}
async function plugCall(method, url, signal) {  // JSON back; an error carries the server's sentence
  const r = await fetch(url, {method, signal});
  if (!r.ok) throw Object.assign(srvError((await r.json().catch(() => ({}))).detail, r.statusText), {status: r.status});
  return r.json();
}
// the licence sheet: the licence to read, nothing to accept (the studio asks for no agreement, as ComfyUI asks none).
// It is also the step for weights gated on Hugging Face: what to agree to there, Check Again, and then Download
let PLUGLIC = null;  // the plugin the sheet shows; then: Download sets it up once Hugging Face lets it
async function plugLicence(id, then) {
  let L; try { L = await plugCall("GET", `/api/plugins/${encodeURIComponent(id)}/licence`); } catch (e) { return toast(t("Could not read the licence: {err}", {err: e.message}), 5000); }
  PLUGLIC = {...L, then: !!then};
  const text = (L.text || "").trim();
  $("pltitle").textContent = t("The Licence of {name}", {name: L.name || id});
  $("plsub").textContent = L.weights || "";
  $("plhf").hidden = !L.hf; if (L.hf) { $("plhfmsg").textContent = loc(L.hf); $("plhfopen").href = L.hf.url; }
  const none = L.problem || (L.hf && !text ? t("The licence is read from Hugging Face once its terms are agreed to there.") : t("The licence text is not in the plugin's folder."));
  $("pltext").innerHTML = text ? esc(L.text) : esc(none) + (L.url ? ` <a href="${esc(L.url)}" target="_blank" rel="noopener">${t("Read it on the maker's page")}</a>` : "");
  $("plstatus").textContent = ""; $("plstatus").classList.remove("warn");
  $("pldownload").hidden = !then; $("pldownload").disabled = !!L.hf;
  $("plcancel").textContent = then ? t("Cancel") : t("Done");
  openSheet("pluglicsheet");
}
function plugLicenceGo() {  // Download, once Hugging Face lets it
  if (!PLUGLIC) return;
  $("pluglicsheet").close();
  if (PLUGLIC.then) plugSetup(PLUGLIC.plugin);
}
async function plugGo(id) {  // Download (or Set Up); weights gated on Hugging Face show what to agree to there first
  const x = plugGet(id); if (!x) return;
  const gated = ((x.state || {}).weights || []).some(w => w.gated && !w.present);
  if (gated) return plugLicence(id, true);  // the sheet says what to do there; its Download starts once it can
  await plugSetup(id);
}
async function plugSetup(id, folder) {
  try {
    const narrate = SETUP.narrate === id;
    const r = folder || narrate ? await api(`/api/plugins/${encodeURIComponent(id)}/setup`, {...(folder && {folder}), ...(narrate && {narrate})})
      : await plugCall("POST", `/api/plugins/${encodeURIComponent(id)}/setup`);
    PLUG.jobs[id] = {job: r.job, plugin: id, state: "running", frac: 0, stage: "starting"};
  }
  catch (e) { toast(t("Could not start: {err}", {err: e.message}), 5000); return loadPlugins(); }
  if (modelPreview?.plugin === id && !modelPreview.job) modelPreview.job = PLUG.jobs[id].job;
  renderPlugins(); plugWatch();
}
let pollingSetup = false;
async function plugWatch() {
  clearTimeout(PLUG.timer);
  if (pollingSetup || !plugBusy()) return;
  pollingSetup = true;
  try {
    const ended = [];
    await Promise.all(Object.values(PLUG.jobs).filter(j => j.state === "running").map(async j => {
      let status;
      try { status = await plugCall("GET", `/api/plugins/jobs/${encodeURIComponent(j.job)}`); }
      catch (e) {
        if (e.status !== 404) { j.reconnecting = true; return; }
        status = {state: "failed", error: e.message};
      }
      if (PLUG.jobs[j.plugin] !== j || j.state !== "running") return;
      Object.assign(j, status, {reconnecting: false});
      if (j.state !== "running") ended.push(j);
    }));
    if (ended.length) { await loadPlugins(); ended.forEach(plugEnded); } else renderPlugins();
  } finally {
    pollingSetup = false;
    if ((setupShown() || modelPreview?.job) && plugBusy()) PLUG.timer = setTimeout(plugWatch, 1000);
  }
}
async function plugEnded(j) {
  const preview = modelPreview?.plugin === j.plugin && modelPreview.job === j.job ? modelPreview : null;
  if (preview) modelPreview = null;
  if (SETUP.narrate === j.plugin && j.state === "done") SETUP.narrate = null;  // a stopped one keeps the choice for its next Download
  if (j.state !== "done") { SETUP.queue = []; SETUP.resume = null; return; }
  loadModels();
  while (SETUP.queue.length) {
    const q = SETUP.queue.shift(), x = ((PLUG.data || {}).plugins || []).find(y => y.short === q || y.id === q);
    if (x && !(x.state || {}).installed) return plugGo(x.id);
  }
  await setupDone(j.plugin);
  if (preview && !PLUG.err && plugGet(j.plugin)?.state?.ready) preview.onReady();
}
function setupClosed() {
  if (!modelPreview?.job) modelPreview = null;
  if (!setupShown() && !modelPreview) clearTimeout(PLUG.timer);
}
async function plugStop(id) {
  if (modelPreview?.plugin === id) modelPreview = null;
  const j = PLUG.jobs[id]; if (!j) return;
  SETUP.queue = []; SETUP.resume = null;
  try { await plugCall("POST", `/api/plugins/jobs/${encodeURIComponent(j.job)}/cancel`); } catch (e) { toast(e.message, 4000); }
  plugWatch();
}
// adding a plugin: a folder or a .zip of one is sent and checked from its plugin.toml alone (nothing in it runs), what was
// found is shown with what a plugin's worker is, and it is copied in only on Add Plugin; set-up stays its row's own step.
// The server refuses the same and more (paths out of the folder, links); the caps are its MAX_BYTES and MAX_FILES.
const PLUGADD = {v: null, token: null, max_mb: 50, max_files: 2000};
let plugAddSequence = 0, plugAdding = false;
const plugAddSkip = path => {  // what add never copies in, as on the server: .git, __pycache__, .venv*, node_modules, .DS_Store, *.pyc
  const parts = String(path).split("/"), name = parts.pop();
  return name === ".DS_Store" || name.endsWith(".pyc") || parts.some(x => [".git", "__pycache__", "node_modules"].includes(x) || x.startsWith(".venv"));
};
const plugMb = mb => mb >= 1000 ? gb(mb) : `${Math.max(1, Math.round(mb))} MB`;
function plugAddOpen(listing = false) {
  if (plugAdding) return;
  plugAddReset();
  $("palink").value = "";
  $("palinkform").hidden = $("pachoose").hidden = listing === true;
  openSheet("plugaddsheet");
}
function plugAddFromListing(id, sha256) {
  plugAddOpen(true);
  plugAddPreview(() => api("/api/plugins/add/link", {id, sha256}));
}
function plugAddCheckLink() {
  const url = $("palink").value.trim();
  if (!/^https:\/\//i.test(url)) return plugAddSay(t("Use a public HTTPS link."), true);
  plugAddPreview(() => api("/api/plugins/add/link", {url}));
}
function plugAddReset() {
  if (plugAdding) return;
  plugAddForget(); PLUGADD.v = null;
  $("paworker").hidden = false; $("paworkflow").hidden = true;
  $("papreview").replaceChildren(); plugAddSay(""); $("pago").disabled = true;
}
function plugAddSay(text, warn) { const s = $("pastatus"); s.textContent = text; s.classList.toggle("warn", !!warn); }
function plugAddForget(stale) {  // a late response can release its own token without cancelling a newer review
  const tok = stale?.token || PLUGADD.token;
  if (!stale?.token) { plugAddSequence++; PLUGADD.token = null; }
  if (tok) fetch(`/api/plugins/add/${encodeURIComponent(tok)}`, {method: "DELETE"}).catch(() => {});
}
function plugAddFolder(list) {
  plugAddReset(); $("palink").value = "";
  const files = [...list].filter(f => !plugAddSkip(f.webkitRelativePath || f.name));
  if (!files.length) return plugAddSay(t("There are no files to add in that folder."), true);
  const fd = new FormData();
  files.forEach(f => { fd.append("files", f, f.name); fd.append("paths", f.webkitRelativePath || f.name); });
  plugAddSend(fd, files);
}
function plugAddZip(f) {
  if (!f) return;
  plugAddReset(); $("palink").value = "";
  const fd = new FormData(); fd.append("zip", f, f.name);
  plugAddSend(fd, [f]);
}
async function plugAddSend(fd, files) {
  if (files.length > PLUGADD.max_files) return plugAddSay(t("The plugin holds more than {n} files.", {n: PLUGADD.max_files}), true);
  if (files.reduce((a, f) => a + f.size, 0) > PLUGADD.max_mb * 1e6) return plugAddSay(t("The plugin is larger than {size}. Leave out its weights: set-up downloads them.", {size: plugMb(PLUGADD.max_mb)}), true);
  await plugAddPreview(async () => {
    const r = await fetch("/api/plugins/add", {method: "POST", body: fd});
    if (!r.ok) throw srvError((await r.json().catch(() => ({}))).detail, r.statusText);
    return r.json();
  });
}
async function plugAddPreview(stage) {
  if (plugAdding) return;
  plugAddReset();
  const sequence = plugAddSequence;
  plugAddSay(t("Checking…"));
  try {
    const v = await stage();
    if (sequence !== plugAddSequence || !$("plugaddsheet").open) {
      if (v.token) plugAddForget(v);
      return;
    }
    PLUGADD.v = v; PLUGADD.token = v.token || null;
    plugAddRender();
  } catch (e) {
    if (sequence === plugAddSequence) plugAddSay(t("Could not add: {err}", {err: e.message}), true);
  }
}
function plugAdds(tasks) {  // the tasks a plugin adds to the Improve and Add menus (its own recipes), in one line; "" when none
  return (tasks || []).length ? t("Adds to the menus: {names}", {names: tj(tasks.map(x => loc(x.title).replace(/…$/, "")))}) : "";
}
function plugAddRender() {
  const v = PLUGADD.v; if (!v) return;
  if (!v.ok) {
    $("papreview").innerHTML = `<div class="lbl-top">${esc(v.name ? t("{name} cannot be added:", {name: v.name}) : t("This plugin cannot be added:"))}</div>`
      + (v.problems || []).map(x => `<div class="err">${esc(ts(x))}</div>`).join("");
    $("pago").disabled = true; return plugAddSay("");
  }
  const lic = v.licence || {}, W = OP_WORDS(), use = {yes: t("commercial use allowed"), conditional: t("commercial use under conditions"), no: t("non-commercial use only")};
  const ops = cap(tj((v.operations || []).map(o => W[String(o).split("/")[0]] || o)));
  const workflow = v.kind === "workflow";
  $("paworker").hidden = workflow; $("paworkflow").hidden = !workflow;
  const licLine = workflow ? "" : [lic.weights || t("no licence stated"), use[lic.commercial_use] || "", lic.verified ? "" : t("unverified")].filter(Boolean).join(" · ");
  const here = workflow ? t("Book workflow. No additional setup required.") : !v.runs_here ? t("It does not run on this computer.") : v.download_mb ? t("Setting it up downloads {size}.", {size: plugMb(v.download_mb)}) : t("Setting it up downloads nothing.");
  const facts = [ops, plugAdds(v.tasks), licLine, here].filter(Boolean);
  if (v.source_url) {
    facts.push(v.listed ? t("Registry checksum matched.") : t("Direct download. Check the publisher before installing."));
    facts.push(v.source_url, "SHA-256 · " + v.sha256);
  }
  let h = `<div class="group"><div class="gr setrow"><div class="glabel"><b>${esc(v.name || v.id)}</b><span class="hint">${esc(loc(v.about))}</span>`
    + facts.map(x => `<span class="hint meta">${esc(x)}</span>`).join("") + `<span class="hint meta">${esc(v.id)} ${esc(v.version || "")}</span></div></div></div>`;
  if (v.replaces) h += `<div class="banner warn" style="margin-top:8px"><span class="msg">${esc(t("{name} {version} is already added: adding this copy replaces it.", {name: v.replaces.name, version: v.replaces.version}))}</span></div>`;
  $("papreview").innerHTML = h;
  $("pago").disabled = !PLUGADD.token; plugAddSay("");
}
async function plugAddGo() {
  const v = PLUGADD.v, tok = PLUGADD.token; if (!v || !tok) return;
  if (plugAdding) return;
  plugAdding = true;
  for (const id of ["pago", "pacancel", "pacheck", "palink", "padir", "pazip"]) $(id).disabled = true;
  plugAddSay(t("Adding…"));
  try {  // replace is sent only when the sheet has said that this copy replaces the installed one
    const r = await fetch(`/api/plugins/add/${encodeURIComponent(tok)}/confirm`, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({replace: !!v.replaces})});
    if (!r.ok) throw srvError((await r.json().catch(() => ({}))).detail, r.statusText);
  } catch (e) { $("pago").disabled = false; return plugAddSay(t("Could not add: {err}", {err: e.message}), true); }
  finally {
    plugAdding = false;
    for (const id of ["pacancel", "pacheck", "palink", "padir", "pazip"]) $(id).disabled = false;
  }
  PLUGADD.token = null; $("plugaddsheet").close();
  toast(v.kind === "workflow" ? t("Added {name}. Open a book chapter to use it.", {name: v.name || v.id})
    : t("Added {name}. Open Settings → Plugins to see its status.", {name: v.name || v.id}), 5000);
  await loadPlugins();
  await refreshPluginConsumers();
}
async function refreshPluginConsumers() {
  await Promise.all([loadModels(), loadBooks()]);
  if (BOOKCH && MODE === "book") renderBookHead();
}
// the model picker (findModel): what a task opens when no model of its kind is set up here, a group's Find More… and
// Models' Find a Model…. It lists the models of that kind the studio has (drawn as the Models sheet's own rows, the same
// Download and progress) alongside Hub matches. Compatibility is checked separately for each result.
// search: counts the searches, so a late answer is never shown for another one; hardware: how each model listed here fits this computer, null until a search has answered
const HUB = {compatible: false, search: 0, hardware: null, chooseTask: false, task: "speech", matches: null, rows: [], busy: false, session: 0};
async function findModel(task, resume, draft, submit = false, compatible = false) {
  HUB.chooseTask = !task; HUB.compatible = compatible;
  HUB.task = task || "speech"; HUB.rows = []; HUB.matches = null; HUB.hardware = null; HUB.session++;
  if (resume) { SETUP.queue = []; SETUP.resume = resume; }
  hubQuery?.abort();
  $("hubq").value = draft ?? ""; hubSay(""); openSheet("hubsheet");
  if (draft === undefined || submit) hubSearch();
  else { hubRender(); $("hubq").focus(); }  // prepared searches wait for the user's Search click
  await loadPlugins(); plugWatch();
}
function hubTask(task) {
  if (HUB.busy || !HUB.chooseTask) return;
  HUB.task = task; HUB.matches = null; HUB.rows = [];
  hubSearch();
}
function hubSay(text, warn) { const s = $("hubstatus"); s.textContent = text; s.classList.toggle("warn", !!warn); }
let hubQuery;
async function hubSearch() {
  hubQuery?.abort();
  const query = hubQuery = new AbortController();
  const q = $("hubq").value.trim();
  HUB.search++; HUB.hardware = null; HUB.rows = []; HUB.matches = q ? [] : null; hubRender(); hubSay(t("Asking Hugging Face…"));
  try {
    const r = await plugCall("GET", `/api/hub/search?task=${encodeURIComponent(HUB.task)}&q=${encodeURIComponent(q)}`, query.signal);
    if (query.signal.aborted) return;
    HUB.rows = r.rows || []; HUB.hardware = r.local_hardware || {}; HUB.matches = r.matches ?? null;
    hubSay(r.warning || (q && !HUB.matches?.length && !HUB.rows.length ? t("No Hub results for “{q}”. Try a different name or a repository link.", {q}) : ""), !!r.warning);
  } catch (e) {
    if (query.signal.aborted) return;
    HUB.matches = []; hubSay(t("Search failed. {err}", {err: e.message}), true);
  }
  hubRender();
}
const HUB_HINT = {speech: "kokoro, chatterbox, mms-tts…", listening: "whisper, parakeet, wav2vec2…", music: "musicgen…", convert: "SoulX-Singer, Vevo2, Seed-VC…", cleaning: "Demucs…"};
function hubRender() {
  if (!$("hubsheet").open) return;
  const label = HUB.task === "speech" ? t("Speaking and singing") : GROUPS()[HUB.task];
  $("hubtitle").textContent = label ? `${t("Find a Model")} · ${label}` : t("Find a Model");
  $("hubsub").textContent = t("Search Hugging Face by name, owner/model or link. Downloads are available for compatible builds.")
    + (SETUP.resume ? " " + t("Leave this open, and what you were doing goes on once it is set up.") : "");
  studioUI.views.hub();
  $("hubgo").disabled = HUB.busy;
  $("hubq").placeholder = HUB_HINT[HUB.task] || t("Model name or repository link");  // names of models of this kind, not words to translate
}
async function hubAdd(i) {
  const x = HUB.rows[i]; if (!x?.runs || HUB.busy) return;
  HUB.busy = true; hubRender(); hubSay(t("Adding…"));
  let p;
  try { p = await api("/api/hub/add", {repo: x.repo, task: HUB.task}); }
  catch (e) { HUB.busy = false; hubRender(); return hubSay(t("Could not add: {err}", {err: e.message}), true); }
  x.plugin = p.id; x.added = true; hubSay("");
  await loadPlugins();
  HUB.busy = false; hubRender();
  await plugGo(p.id);  // its download starts in its row, among the models for this
}
async function plugRemove(id, check) {  // a model bundled with the studio loses its weights and stays listed; a plugin you added goes
  const x = plugGet(id); if (!x) return;
  const said = x.source === "external" ? t("Remove it from Kakapo. The original files stay in their folder.")
    : x.source === "installed" ? t("Its folder, its environment and its downloaded weights are deleted from this computer.")
    : t("Its {size} of weights are deleted from this computer. You can download it again later.", {size: gb((x.variant || {}).download_mb || 0)});
  if (!await ask(t("Remove {name}?", {name: x.name || id}), said, t("Remove"), true)) return;
  if (check) await check();
  try {
    await plugCall("DELETE", `/api/plugins/${encodeURIComponent(id)}`); delete PLUG.jobs[id];
    const result = HUB.rows.find(r => r.plugin === id); if (result) result.added = false;
  } catch (e) { toast(t("Could not remove: {err}", {err: e.message}), 5000); }
  await loadPlugins();
  await refreshPluginConsumers();
}
