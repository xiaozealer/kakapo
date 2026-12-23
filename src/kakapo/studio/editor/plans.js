// ---- the plan panel: steps in plain words, each with the model that will do it and why, shown before anything runs.
// Run runs exactly these steps. showPlan(steps, onRun): steps [{what, model, why, …}]; onRun(steps) is awaited, and the
// sentence of an error it throws is shown.
let PLAN = null;
async function pjCaps() {  // what the models in use can do, and every plugin's name (a model shown without one is named from these)
  if (PJ.caps === undefined) {
    const [caps, plugs] = await Promise.all([pjApi("GET", "/api/capabilities").catch(() => null), pjApi("GET", "/api/plugins").catch(() => null)]);
    PJ.caps = caps; PJ.plugs = (plugs && plugs.plugins) || [];
    PJ.plugs.forEach(x => { if (x.id && x.name) PJ_NAMES[x.id] ??= x.name; });
  }
  return PJ.caps;
}
function showPlan(steps, onRun, redo) {  // a step with "missing" has no model set up: its row says which, and Run waits. redo: make the plan again
  const runnable = !steps.some(s => s.missing);
  PLAN = {steps, onRun, busy: false, runnable, redo};
  $("planlist").innerHTML = steps.map((s, k) => `${s.gtitle && (!k || steps[k - 1].group !== s.group) ? `<li class="pj-pg">${esc(s.gtitle)}</li>` : ""}<li><span class="pj-pn">${k + 1}</span><div><div class="pj-pw">${esc(s.what)}</div>
    ${s.model ? `<div class="pj-pm">${ic("sparkles")}${esc(s.model)}${s.task ? " · " + modelsLink(s.task, t("Manage Models…")) : ""}</div>` : ""}${s.why ? `<div class="small" style="line-height:1.45">${esc(s.why)}</div>` : ""}
    ${s.missing ? `<div class="warn">${esc(s.missing)}${s.task ? " " + findLink(s.task, t("Choose a Model…"), `planFind(${q(s.task)})`) : ""}</div>` : ""}</div></li>`).join("");
  $("planlist").hidden = $("planhelp").hidden = false; $("planprog").hidden = true; planButtons("plan");
  $("planstatus").textContent = runnable ? "" : t("The plan cannot run until every step can: each says what it needs.");
  $("planstatus").classList.toggle("warn", !runnable); $("plango").disabled = !runnable;
  openSheet("plansheet"); (runnable ? $("plango") : $("plancancel")).focus();
}
function planFind(task) {  // a step without a model: the picker; the plan is made again once one is set up
  const redo = PLAN && PLAN.redo;
  findModel(task, redo ? {still: () => $("plansheet").open, run: () => { $("plansheet").close(); redo(); }} : null);
}
function planButtons(phase) {  // plan: Cancel, Run · running: Close, Stop · ended: Done
  $("plancancel").hidden = $("plango").hidden = phase !== "plan";
  $("planclose").hidden = $("planstop").hidden = phase !== "running";
  $("plandone").hidden = phase !== "ended";
}
async function runPlan() {
  if (!PLAN || PLAN.busy || !PLAN.runnable) return;
  PLAN.busy = true; $("plango").disabled = true; $("planstatus").classList.remove("warn");
  $("planstatus").innerHTML = `<span class="spin"></span>${esc(t("Starting…"))}`;
  try { await PLAN.onRun(PLAN.steps); $("planstatus").textContent = ""; if (PJ.job) pjShowJob(); else $("plansheet").close(); }
  catch (e) { $("planstatus").textContent = cap(e.message); $("planstatus").classList.add("warn"); toast(t("Could not run the plan: {err}", {err: e.message}), 6000); }
  if (PLAN) PLAN.busy = false; $("plango").disabled = false;
}
async function pjStarter(kind) {  // the starter plans: one step for the selected clip
  const c = PJ.sel && pjClip(PJ.sel);
  if (!c) return toast(t("Select a clip on the timeline first"));
  const caps = await pjCaps() || {}, cp = caps[kind === "music" ? "separate" : "enhance"], name = c.name || t("the clip");
  const why = cp && cp.reason ? cp.reason[LANG] || cp.reason.en || "" : "";
  const step = kind === "music"
    ? {what: t("Separate the voice from the music in “{name}”, and put each on a track of its own.", {name}), op: "separate/1", args: {stems: ["speech", "music"]},
      why: why || t("The voice stays where it is and the music goes to a new track, so nothing is lost.")}
    : {what: t("Clean up “{name}”: take out noise and room echo, and keep the voice.", {name}), op: "enhance/1", args: {},
      why: why || t("The cleaned recording becomes a new take of the clip; the take it has now stays.")};
  Object.assign(step, {clip: c.id, model: cp ? cp.name || pjModelName(cp.plugin) : t("Chosen for this computer when it runs")});
  showPlan([step], pjRunPlan);
}
// ---- Separate into Tracks: the models that serve separate/1, as GET /api/discovery reports them (the same answer the
// assistant reads), each with the tracks it declares. Nothing here knows a model: its tracks are its report's stems.
const STEMS_UI = {models: [], pick: null, off: Object.create(null), mute: true, clip: null, project: null};
const STEMS_LEGACY = ["speech", "music", "other"];
const pjSplittable = c => !!c && !!pjTake(c) && ["audio", "music"].includes(c.kind || "audio") && !pjLocked(pjTrackOf(c));
const splitTask = m => (m.tasks || []).find(x => x.op === "separate/1");
const splitStems = m => { const f = (splitTask(m) || {}).capabilities?.stems; return f && Array.isArray(f.value) ? f : null; };
function stemName(s) {  // the stem role, in the page's language where known
  const own = STEMS_LEGACY.includes(s) ? s : s.replace(/_/g, " ").replace(/^./, x => x.toUpperCase());
  const known = {vocals: t("Vocals"), drums: t("Drums"), bass: t("Bass"), guitar: t("Guitar"), piano: t("Piano"), other: t("Other"),
                 speech: t("Speech"), music: t("Music")};
  return known[s] || own;
}
async function pjSplit() {
  const c = PJ.sel && pjClip(PJ.sel);
  if (!c) return toast(t("Select a clip on the timeline first"));
  if (!pjSplittable(c)) return toast(t("This does not apply to the selected clip."));
  const overlap = Object.values(pjClips()).some(other => other.id !== c.id && pjTake(other)
    && !(other.payload?.stem && other.payload.source === c.id)
    && pjStart(other) < pjStart(c) + pjDur(c) && pjStart(c) < pjStart(other) + pjDur(other));
  const offerSolo = pjShown() && (overlap || pjTracks().some(track => track.solo));
  Object.assign(STEMS_UI, {clip: c.id, project: PJ.id, off: Object.create(null), mute: true, offerSolo, solo: offerSolo});
  $("splitbody").innerHTML = `<div class="small"><span class="spin"></span>${esc(t("Reading what the models here can do…"))}</div>`;
  $("splitstatus").textContent = ""; $("splitgo").disabled = true;
  openSheet("splitsheet");
  let r;
  try { r = await pjApi("GET", "/api/discovery?op=" + encodeURIComponent("separate/1")); }
  catch (e) { $("splitbody").innerHTML = `<div class="warn">${esc(t("Could not read the models: {err}", {err: e.message}))}</div>`; return; }
  if (!$("splitsheet").open || STEMS_UI.clip !== c.id) return;
  STEMS_UI.models = ((r && r.models) || []).filter(m => splitTask(m) && splitTask(m).state !== "unsupported" && splitStems(m))
    .sort((a, b) => (b.ready ? 1 : 0) - (a.ready ? 1 : 0));
  const kept = pref("splitModel");
  STEMS_UI.pick = (STEMS_UI.models.find(m => m.subject.id === kept && m.ready) || STEMS_UI.models.find(m => m.ready) || STEMS_UI.models[0] || {subject: {}}).subject.id || null;
  splitRender();
}
function splitRender() {
  const m = STEMS_UI.models.find(x => x.subject.id === STEMS_UI.pick);
  if (!STEMS_UI.models.length) {
    $("splitbody").innerHTML = `<div class="warn">${esc(t("No model here separates a recording into tracks yet."))} ${modelsLink("cleaning", t("Models…"))}</div>`;
    $("splitgo").disabled = true; return;
  }
  const word = x => {
    if (!x.ready) return t("Needs setup");
    return splitTask(x).state === "verified" ? t("Checked on this computer") : t("Not checked on this computer yet");
  };
  const models = STEMS_UI.models.map((x, i) => {
    const id = "split-m-" + i, n = splitStems(x).value.length;
    const name = pjChoiceName(STEMS_UI.models.map(m => m.subject), x.subject), count = tn(n, "1 track", "{n} tracks");
    const hint = name.includes(count) ? word(x) : count + " · " + word(x);
    return `<div class="gr"><label class="glabel" for="${id}">${esc(name)}<span class="hint">${esc(hint)}</span></label>
      <input type="radio" name="splitmodel" id="${id}" value="${esc(x.subject.id)}" ${x.subject.id === STEMS_UI.pick ? "checked" : ""}></div>`;
  }).join("");
  const f = m && splitStems(m), seen = new Set((f && f.verified) || []);
  const partial = f && seen.size < f.value.length;
  const tracks = f ? f.value.map(s => `<div class="gr"><label class="glabel" for="split-s-${esc(s)}">${esc(stemName(s))}${partial && seen.has(s) ? `<span class="hint">${ic("check")}${esc(t("Made here before"))}</span>` : ""}</label>
      <input type="checkbox" data-stem="${esc(s)}" id="split-s-${esc(s)}" ${STEMS_UI.off[s] ? "" : "checked"}></div>`).join("") : "";
  $("splitbody").innerHTML = `<div class="glabel" style="margin-bottom:4px">${esc(t("Model"))}</div><div class="group">${models}</div>
    ${f ? `<div class="glabel" style="margin:12px 0 4px">${esc(t("Tracks to make"))}</div><div class="group">${tracks}</div>` : ""}
    <div class="group" style="margin-top:12px"><div class="gr"><label class="glabel" for="split-mute">${esc(t("Mute the original"))}<span class="hint">${esc(t("It stays on the timeline, lined up with the new tracks, so nothing plays twice. Unmute it to compare."))}</span></label>
      <input type="checkbox" id="split-mute" ${STEMS_UI.mute ? "checked" : ""}></div>
      ${STEMS_UI.offerSolo ? `<div class="gr"><label class="glabel" for="split-solo">${esc(t("Solo the separated tracks"))}<span class="hint">${esc(t("Hear only these tracks. This replaces other solos and affects mix export."))}</span></label>
      <input type="checkbox" id="split-solo" ${STEMS_UI.mute && STEMS_UI.solo ? "checked" : ""} ${STEMS_UI.mute ? "" : "disabled"}></div>` : ""}</div>
    ${m && !m.ready ? `<div class="warn" style="margin-top:10px">${esc(t("{name} is not set up yet.", {name: m.subject.name || m.subject.id}))} <button type="button" class="linkbtn" id="splitsetup">${ic("down")}${esc(t("Set Up…"))}</button></div>` : ""}`;
  const splitSetup = $("splitsetup");
  if (splitSetup) splitSetup.onclick = () => { const clip = STEMS_UI.clip; $("splitsheet").close(); openSetup((splitTask(m) || {}).task || "cleaning", "library", m.subject.id, () => { if (PJ.sel === clip) pjSplit(); }); };
  splitCount();
}
function splitChosen() {
  const m = STEMS_UI.models.find(x => x.subject.id === STEMS_UI.pick), f = m && splitStems(m);
  return f ? f.value.filter(s => !STEMS_UI.off[s]) : [];
}
function splitCount() {
  const m = STEMS_UI.models.find(x => x.subject.id === STEMS_UI.pick), n = splitChosen().length;
  $("splitgo").disabled = !m || !m.ready || !n;
  $("splitstatus").textContent = m && m.ready && !n ? t("Choose at least one track.") : "";
}
function splitChange(e) {
  const el = e.target;
  if (el.name === "splitmodel") { STEMS_UI.pick = el.value; STEMS_UI.off = Object.create(null); return splitRender(); }
  if (el.dataset.stem) STEMS_UI.off[el.dataset.stem] = !el.checked;
  if (el.id === "split-mute") {
    STEMS_UI.mute = el.checked;
    if ($("split-solo")) {
      $("split-solo").disabled = !el.checked;
      $("split-solo").checked = el.checked && STEMS_UI.solo;
    }
  }
  if (el.id === "split-solo") STEMS_UI.solo = el.checked;
  splitCount();
}
async function splitGo() {
  const m = STEMS_UI.models.find(x => x.subject.id === STEMS_UI.pick), stems = splitChosen(), c = pjClip(STEMS_UI.clip);
  if (!m || !m.ready || !stems.length || !c || PJ.id !== STEMS_UI.project) return;
  pref("splitModel", m.subject.id);
  const name = c.name || t("the clip");
  const step = {what: t("Separate “{name}” into {tracks}, each on a track of its own.", {name, tracks: stems.map(stemName).join(", ")}),
    op: "separate/1", plugin: m.subject.id, clip: c.id, args: {stems, original: STEMS_UI.mute ? "mute" : "keep"}, model: m.subject.name};
  if (STEMS_UI.mute && STEMS_UI.solo) step.args.solo = true;
  $("splitgo").disabled = true; $("splitstatus").innerHTML = `<span class="spin"></span>${esc(t("Starting…"))}`;
  try {
    await pjRunPlan([step]);
    $("splitsheet").close();
    PLAN = {steps: [step], onRun: pjRunPlan, busy: false, runnable: true};
    if (PJ.job) pjShowJob();
  } catch (e) { $("splitstatus").textContent = cap(e.message); $("splitgo").disabled = false; }
}
async function pjRunPlan(steps, rows = steps) {  // rows: what each step is, in words, for its progress
  const r = await pjApi("POST", pjUrl("/run"), {plan: steps.map(s => ({op: s.op, ...(s.plugin ? {plugin: s.plugin} : {}), args: s.args || {}, ...(s.clip ? {clip: s.clip} : {})}))});
  pjFollow(r && r.job, rows.map(s => s.what || ""), steps.map(s => typeof s.clip === "string" ? s.clip : null));
}
// ---- a plan that runs (CONTRACTS §9.2): GET /api/jobs/{id} until it ends; each step with what it is doing, the model and why,
// a mark when it was answered from what was made before, its error when it failed. The project is read again as steps end,
// so what they made appears while later steps run. PJ.job = {id, project, what: [words per step], st: the last status}
const PJ_DONE = ["done", "failed", "cancelled"];
function pjFollow(id, what = [], targets = []) {
  if (!id) { PJ.job = null; return pjLoad(); }
  clearTimeout(PJ.watch);
  PJ.job = {id, project: PJ.id, what, targets, st: null, ended: 0};
  const job = PJ.job;
  const poll = async () => {
    if (PJ.job !== job) return;
    let st;
    try { st = await pjApi("GET", `/api/jobs/${encodeURIComponent(id)}`); }
    catch (e) {
      if (e.status === 404) { PJ.job = null; pjRender(); return job.project === PJ.id && pjLoad(); }  // gone (or a server without jobs): what was made is on the timeline
      PJ.watch = setTimeout(poll, 3000); return;
    }
    if (PJ.job !== job) return;
    job.st = st;
    const ended = st.steps.filter(s => PJ_DONE.includes(s.state)).length, over = PJ_DONE.includes(st.state);
    if ((ended !== job.ended || over) && job.project === PJ.id) {
      await pjLoad();
      // Web Audio scheduled the old mix before separation. Reschedule it with the new mixer state.
      if (job.project === PJ.id && PJ.playing && ended !== job.ended && st.steps.some(s => s.op === "separate/1" && s.state === "done")) pjPlay(PJ.t);
    }
    job.ended = ended;
    st.steps.forEach(s => { if (s.plugin && s.plugin.id && s.plugin.name) PJ_NAMES[s.plugin.id] = s.plugin.name; });
    pjJobShow();
    if (job.targets.includes(PJ.sel) && job.project === PJ.id) renderInspector();
    if (over) return pjJobEnded(job);
    PJ.watch = setTimeout(poll, 900);
  };
  pjJobShow(); poll();
}
const pjJobHere = () => PJ.job && PJ.job.project === PJ.id && !(PJ.job.st && PJ_DONE.includes(PJ.job.st.state)) ? PJ.job : null;
function pjJobLine(job) {  // the toolbar's line while a plan runs
  const st = job.st; if (!st) return t("Starting…");
  const k = st.current ?? st.steps.findIndex(s => s.state === "running"), s = st.steps[k];
  const doing = s ? cap(ts(s.stage) || job.what[k] || pjOpLabel(s.op)) : st.state === "queued" ? t("Waiting for the model to be free…") : t("Working…");
  const seq = job.seq && job.seq.items.length > 1 ? t("Task {k} of {n}", {k: job.seq.k + 1, n: job.seq.items.length}) + " · " : "";
  const amount = stageWork(s?.progress).text;
  const elapsed = mmss(Math.max(0, Date.now() / 1000 - (st.started || st.created || Date.now() / 1000)));
  return seq + (st.steps.length > 1 && s ? t("Step {k} of {n}", {k: k + 1, n: st.steps.length}) + " · " : "") + [doing, amount, elapsed].filter(Boolean).join(" · ");
}
function pjStepWord(s) {
  return s.state === "waiting" ? t("waiting") : s.state === "running" ? cap(ts(s.stage) || "") || t("working")
    : s.state === "done" ? (s.secs != null && !s.cache_hit ? `${t("done")} · ${secs(+s.secs)}` : t("done")) : s.state === "failed" ? t("failed") : t("stopped");
}
function pjStepsHtml(steps, what) {  // a job's steps: what each is doing, the model and why (and where, when somewhere else)
  const cls = s => s.state === "done" ? "done" : s.state === "failed" || s.state === "cancelled" ? "warn" : s.state === "running" ? "on" : "";
  return steps.map((s, k) => `<li class="${cls(s)}"><span class="dsp-ic"></span><div>
      <b>${esc(what[k] || cap(pjOpLabel(s.op)))}</b> <span class="small">${esc(pjStepWord(s))}</span>
      ${s.plugin && (s.plugin.name || s.plugin.id) ? `<div class="pj-pm">${ic("sparkles")}${esc(s.plugin.name || pjModelName(s.plugin.id))}${s.remote ? " " + pjRemoteMark(t("Runs on {host}", {host: s.remote.host || t("another computer")})) : ""}</div>` : ""}
      ${s.reason ? `<div class="dsp-sub">${esc(loc(s.reason))}</div>` : ""}
      ${s.conversion_warning ? `<div class="warn">${esc(conversionNote(s.conversion_warning))}</div>` : ""}
      ${s.cache_hit ? `<div class="dsp-sub">${ic("check")}${t("Answered from what was made before: no model ran.")}</div>` : ""}
      ${s.failed_items && s.state !== "failed" ? `<div class="dsp-sub">${esc(tn(s.failed_items, "1 item failed.", "{n} items failed."))}</div>` : ""}
      ${s.state === "running" && (steps.length > 1 || PJ.job?.seq?.items?.length > 1) ? `<div class="small">${esc(stageWork(s.progress).text)}</div>${workBar(s.progress, pjStepWord(s))}` : ""}
      ${s.error && s.state !== "cancelled" ? `<div class="dsp-err">${esc(ts(s.error))}${s.recovery?.message ? " " + esc(loc(s.recovery.message)) : ""}</div>` : ""}</div></li>`).join("");
}
function pjJobHtml(job) {
  const st = job.st, seq = job.seq && job.seq.items.length > 1 ? job.seq : null;
  if (!st) return `<div class="dsp"><div class="dsp-now"><span class="spin"></span><div>${t("Starting…")}</div></div></div>`;
  const more = seq && seq.k < seq.items.length - 1, state = st.state === "done" && more ? (seq.err ? "failed" : "running") : st.state;  // a sequence is done with its last plan
  const over = PJ_DONE.includes(state);
  const head = state === "done" ? t("Done. What was made is on the timeline.") : state === "failed" ? t("A step failed. What the other steps made is on the timeline.")
    : state === "cancelled" ? t("Stopped. What was made before is kept.") : state === "queued" ? t("Waiting for the model to be free…") : t("Running the plan…");
  const el = ((st.finished || Date.now() / 1000) - (st.started || st.created || Date.now() / 1000));
  const progress = seq ? {source: "measured", completed: seq.k + (st.state === "done" ? 1 : 0), total: seq.items.length, unit: "items"} : st.progress;
  const amount = over ? "" : stageWork(progress).text;
  const steps = !seq ? pjStepsHtml(st.steps, job.what) : seq.items.map((it, i) => `<li class="pj-pg">${esc(it.rows[0] ? it.rows[0].gtitle : "")}</li>${
    i < seq.k ? pjStepsHtml((seq.sts[i] || {}).steps || [], it.rows.map(r => r.what)) : i === seq.k ? pjStepsHtml(st.steps, job.what)
      : it.rows.map(r => `<li><span class="dsp-ic"></span><div><b>${esc(r.what)}</b> <span class="small">${esc(over ? t("not run") : t("waiting"))}</span></div></li>`).join("")}`).join("");
  return `<div class="dsp"><div><div class="dsp-top"><b>${esc(head)}</b><span class="small">${amount ? esc(amount) + " · " : ""}${mmss(Math.max(0, el))}</span></div>
      ${over ? "" : workBar(progress, head)}</div>
    ${st.error && !st.steps.some(s => s.error) ? `<div class="dsp-err">${esc(ts(st.error))}</div>` : ""}${seq && seq.err ? `<div class="dsp-err">${esc(t("Could not run the plan: {err}", {err: seq.err}))}</div>` : ""}
    <ol class="dsp-steps">${steps}</ol></div>`;
}
function pjJobShow() {  // the sheet (when it shows this job) and the toolbar
  const job = PJ.job;
  const next = job && job.seq && job.st && job.st.state === "done" && !job.seq.err && job.seq.k < job.seq.items.length - 1 && job.seq.project === PJ.id;  // a sequence goes on
  if (job && $("plansheet").open && PLAN && PLAN.job === job.id) { setHtml($("planprog"), pjJobHtml(job)); planButtons(job.st && PJ_DONE.includes(job.st.state) && !next ? "ended" : "running"); }
  if (pjShown()) pjRender();
}
function pjShowJob() {  // the plan sheet shows the running plan's progress
  const job = PJ.job; if (!job) return;
  PLAN = {...(PLAN || {}), job: job.id, busy: false};
  $("planlist").hidden = $("planhelp").hidden = true; $("planprog").hidden = false; $("planprog")._h = null; $("planstatus").textContent = "";
  openSheet("plansheet"); pjJobShow();
  ($("planstop").hidden ? $("plandone") : $("planclose")).focus();
}
async function pjStopJob() {
  const job = PJ.job; if (!job) return;
  $("planstop").disabled = true;
  try { job.st = await pjApi("POST", `/api/jobs/${encodeURIComponent(job.id)}/cancel`); } catch (e) { toast(t("Could not stop the plan: {err}", {err: e.message}), 5000); }
  $("planstop").disabled = false; pjJobShow();
}
async function pjJobEnded(job) {
  if (job.seq && await pjSeqNext(job)) return;  // the next plan of a sequence runs
  const st = job.st, failed = st.steps.find(s => s.state === "failed");
  if (!($("plansheet").open && PLAN && PLAN.job === job.id))
    toast(st.state === "done" ? t("The plan is done. What it made is on the timeline.") : st.state === "cancelled" ? t("The plan was stopped.")
      : t("A step of the plan failed: {err}", {err: ts((failed && failed.error) || st.error || "")}), st.state === "failed" ? 8000 : 4000);
  PJ.busy = ""; pjRender();
}
