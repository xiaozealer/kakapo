// ---- intents (CONTRACTS §9.3): what the user asks for, in their words, from the server; the page never builds those plans.
// A server without them answers 404: the two starters above stay, as they were.
async function pjIntents(clip) {
  if (PJ.intents === null || !PJ.id) return null;
  try {
    const r = await pjApi("GET", `/api/intents?project=${encodeURIComponent(PJ.id)}${clip ? "&clip=" + encodeURIComponent(clip) : ""}`);
    PJ.intents = Array.isArray(r) ? r : (r && r.intents) || [];
  } catch (e) { if (e.status === 404 || e.status === 405) PJ.intents = null; else { toast(t("Could not read what can be done: {err}", {err: e.message}), 5000); return PJ.intents || null; } }
  return PJ.intents;
}
const PJ_GROUP_ICON = {improve: "sparkles", translate: "speaker", add: "plus"};
const pjNoModel = x => x.available === false && !!x.task;  // what the task needs is a model of its kind: pressing it opens the picker
function pjIntentWhy(x, c) {  // the sentence for a task that cannot be done now ("" when it can)
  const needClip = x.needs === "clip" && !c, kind = c && x.needs === "clip" && (x.kinds || []).length && !x.kinds.includes(c.kind || "audio");
  return x.available === false ? loc(x.missing) || t("No model that can do this is set up.") : needClip ? t("Select a clip on the timeline first")
    : kind ? t("This does not apply to the selected clip.") : "";
}
function pjIntentItems(list, c) {  // menu items, grouped as the intents say; one not available is shown disabled with its sentence
  const groups = [...new Set(list.map(x => x.group || "improve"))];
  return groups.map(g => list.filter(x => (x.group || "improve") === g).map(x => {
    const why = pjIntentWhy(x, c), off = why && !pjNoModel(x);
    const title = loc(x.title).replace(/…$/, "");
    const duplicate = x.plugin && list.some(y => y.id !== x.id && loc(y.title).replace(/…$/, "") === title);
    const label = duplicate ? title + " · " + x.plugin.name : title;
    return `<button role="menuitem" data-intent="${esc(x.id)}" ${off ? "disabled" : ""} title="${esc(loc(x.about))}">${ic(PJ_GROUP_ICON[g] || "sparkles")}${esc(label)}…</button>
      ${why ? `<div class="mhint">${esc(why)}${pjNoModel(x) ? " " + esc(t("Press it to choose one and download it.")) : ""}</div>` : ""}`;
  }).join("")).join("<hr>");
}
// Right-click a clip for its manual tasks or a blank track for Add and import.
const PJ_ADD_KIND = {"add-speech": "dialogue", "add-music": "music", "add-effect": "effects"};  // the kind of track each Add task's result goes on
let CTX = null;  // what the open menu is about: {strip, clip}, or {strip, at, track, kind} for a place on a track
// Keep a reference to the exact object under the pointer until its menu is
// used. Clip IDs repeat across projects and a delayed menu can outlive a load.
let contextSequence = 0;
const editWithAI = () => `<button role="menuitem" data-do="assistant" title="${t("Describe an edit and preview it before applying")}">${ic("sparkles")}${t("Edit with AI…")}</button><hr>`;
// Keep the first menu compact, even when no optional models are installed.
// Only show the task catalog and its setup requirements on explicit request.
const moreTools = (icon, label) => `<button role="menuitem" data-do="tools" aria-haspopup="menu">${ic(icon)}${esc(label)}${ic("chev")}</button>`;
const backTo = label => `<button role="menuitem" data-do="back">${ic("chev")}${esc(label)}</button><hr>`;
function clipContextMenu(ctx, tools = false) {
  const menu = $("pjctx"), {source: c, list: tasks, x, y} = ctx;
  const name = esc(c.name || c.id);
  const quick = tasks.filter(x => x.id === "change-voice" && x.available);
  const list = tasks.filter(x => !quick.includes(x));
  menu.innerHTML = `<div class="mhead clip-name" title="${name}">${name}</div>` + (tools
    ? backTo(t("Back to clip")) + pjIntentItems(list, c)
    : (pjTake(c) && c.kind !== "video" ? editWithAI() : "")
      + pjIntentItems(quick, c)
      + (list.length ? moreTools("tune", t("More clip tools")) + "<hr>" : "")
      + (pjSplittable(c) ? `<button role="menuitem" data-do="split">${ic("tracks")}${t("Separate into Tracks…")}</button>` : "")
      + pjEditMenu(c)
      + `<button role="menuitem" class="destructive" data-do="del">${ic("trash")}${t("Delete Clip")}</button>`);
  openPopAt(menu, x, y);
}
function lineContextMenu(ctx, tools = false) {
  const menu = $("pjctx"), {line, index, x, y, adds, at} = ctx;
  const where = t("Line {n}", {n: index + 1}) + (adds ? " · " + evClock(at) : "");
  menu.innerHTML = `<div class="mhead">${esc(where)}</div>` + (tools
    ? backTo(t("Back to line")) + adds
    : editWithAI()
      + `<button role="menuitem" data-do="line-play" ${line.res ? "" : "disabled"}>${ic("play")}${t("Play")}</button>`
      + `<button role="menuitem" data-do="line-edit" ${line.res && !line.busy ? "" : "disabled"}>${ic("wave")}${t("Edit Recording")}</button>`
      + (adds ? "<hr>" + moreTools("plus", t("Add Audio")) : ""));
  openPopAt(menu, x, y);
}
function lineContext(e) {
  const el = e.target.closest(".ln[data-i]"), ch = abBook();
  if (!el || !ch || !abChapterShown() || e.target.closest("input, textarea, select, a")) return;
  const selection = window.getSelection();
  if (e.target.closest("[contenteditable]") && selection && !selection.isCollapsed) return;
  const index = +el.dataset.i, line = lines()[index];
  if (!line) return;
  e.preventDefault();
  contextSequence++;
  const box = el.getBoundingClientRect();
  select(index, false);
  CTX = {chapter: ch, line, index, x: e.clientX || box.left + 8, y: e.clientY || box.bottom};
  lineContextMenu(CTX);
}
async function pjContext(e) {
  const strip = e.currentTarget.id === "abbody", kept = strip && !abBook();  // kept: the lines kept in this browser (the sample chapter)
  if (!kept && (strip ? PJ.list == null : !PJ.p)) return;
  const inner = e.target.closest(".pj-inner"); if (!inner || e.target.closest(".pj-th, .pj-ruler, input, textarea")) return;  // a name being typed keeps the system's menu
  e.preventDefault();
  const sequence = ++contextSequence;
  if (kept) {  // their music and sounds are laid on a copy in the timeline: the menu says so and opens one
    const [, , on, why] = chCopyState(), menu = $("pjctx");
    CTX = {strip, kept: true};
    menu.innerHTML = `<div class="mhead">${esc(t("Music and sounds go on a copy of this chapter in the timeline."))}</div>`
      + `<button role="menuitem" data-do="copy" ${on ? "" : "disabled"}>${ic("tracks")}${esc(t("Open a Copy in Timeline"))}</button>`
      + (on ? "" : `<div class="mhead">${esc(why)}</div>`);
    return openPopAt(menu, e.clientX, e.clientY);
  }
  const menu = $("pjctx"), el = e.target.closest(".pj-clip[data-cid]"), box = (el || e.target).getBoundingClientRect();
  const x = e.clientX || box.left + 8, y = e.clientY || box.bottom;  // from the keyboard: at the clip
  if (el && (!strip || abPj())) {
    const c = pjClip(el.dataset.cid); if (!c) return;
    if (!strip && PJ.extraClips?.includes(c.id)) {
      PJ.extraClips = PJ.extraClips.map(id => id === c.id ? PJ.sel : id);
      PJ.sel = c.id; pjMarkSel(); renderInspector();
    } else if (PJ.sel !== c.id) pjSelect(c.id);
    const lk = pjLocked(pjTrackOf(c));
    if (lk) { CTX = {strip, clip: c.id}; menu.innerHTML = `<div class="mhead">${ic("lock")} ${esc(ts(pjTrackOf(c).locked))}</div>`; return openPopAt(menu, x, y); }
    const list = ((await pjIntents(c.id)) || []).filter(it => it.group !== "add");
    if (sequence !== contextSequence || PJ.sel !== c.id || pjClip(c.id) !== c || (strip ? !abPj() : !pjShown())) return;
    const at = e.clientX ? pjStart(c) + (e.clientX - box.left) / (strip ? AB.pps : PJ.pps) : PJ.t;
    CTX = {strip, clip: c.id, source: c, project: PJ.id, x, y, list, at};
    return clipContextMenu(CTX);
  }
  const row = e.target.closest(".pj-row"), ln = strip && e.target.closest(".ab-ln");
  const at = r3(Math.max(0, (e.clientX - inner.getBoundingClientRect().left - PJ_HEAD) / (strip ? AB.pps : PJ.pps)));
  const tr0 = row && row.dataset.tid && (!strip || abPj()) ? pjTracks().find(it => it.id === row.dataset.tid) : null;
  const tr = pjLocked(tr0) ? null : tr0;  // nothing is added to a locked track: what is added there goes on a track of its own
  const kind = tr ? tr.kind : (row && row.dataset.kind) || "", own = kind === "music" || kind === "effects", speech = strip && !!tr && kind === "dialogue";
  const chapter = ln && abBook(), line = ln && lines()[+ln.dataset.line];
  if (ln) select(+ln.dataset.line);
  const list = speech ? [] : strip ? (await abAdds()).filter(it => !own || AB_KIND[it.id] === kind) : ((await pjIntents()) || []).filter(it => it.group === "add");
  const files = !strip ? [["", t("Add a File Here…")]] : speech ? [["dialogue", t("Add a File Here…")]]  // a Speech track added on the strip: a file on it
    : [["music", t("Music from a File…")], ["effects", t("Sound from a File…")]].filter(([k]) => !own || k === kind);  // on the strip: for the track clicked
  if (sequence !== contextSequence || (ln && (chapter !== abBook() || line !== lines()[+ln.dataset.line]))) return;
  CTX = {strip, at, track: tr ? tr.id : null, kind, x, y, chapter, line, index: ln && +ln.dataset.line};
  const adds = (list.length ? pjIntentItems(list, null) + "<hr>" : "")
    + files.map(([k, name]) => `<button role="menuitem" data-do="file" data-kind="${k}">${ic("plus")}${esc(name)}</button>`).join("");
  if (chapter && line) {
    CTX.adds = adds;
    return lineContextMenu(CTX);
  }
  menu.innerHTML = `<div class="mhead">${esc(t("At {time}", {time: evClock(at)}))}</div>` + adds;
  if (!strip && !PJ.playing) pjSeek(at);  // the playhead shows where it will start
  openPopAt(menu, x, y);
}
function pjAddAt(id, at) {  // an Add task from a right click: what it makes starts there, on that track when it is one of its kind
  if (at.strip) return abIntent(id, {at: r1(at.at), track: at.track && AB_KIND[id] === at.kind ? at.track : null});
  pjIntent(id, {track: at.track && PJ_ADD_KIND[id] === at.kind ? at.track : null, values: {start_s: r1(at.at)}});
}
function pjFileAt(at, kind) {  // a file chosen from a right click: on that track, starting where the click was (the strip's Add Audio…: at the selected line)
  const f = $("pjfileat"); f.accept = PJ_ACCEPT;
  Object.assign(f.dataset, {strip: at.strip ? "1" : "", kind: kind || "", tid: at.track && (!at.strip || at.kind === kind) ? at.track : "", at: at.at != null ? String(at.at) : ""});
  f.click();
}
async function pjIntentMenu(which) {  // manual clip actions or Add
  const btn = $(which === "add" ? "pjaddbtn" : "pjmore"), menu = $(which === "add" ? "pjaddimenu" : "pjfixmenu");
  if (menu.matches(":popover-open")) return menu.hidePopover();
  const c = PJ.sel && pjClip(PJ.sel), list = await pjIntents(c && c.id);
  if (!list) {  // no intents here: the built-in entries
    $("pjfixintents").hidden = true; $("pj-music").hidden = $("pj-clean").hidden = false; $("pjaddbtn").hidden = true;
    if (which === "add") return;
    return openPop(menu, btn, "right");
  }
  const mine = list.filter(x => which === "add" ? x.group === "add" : x.group !== "add");
  const html = mine.length ? pjIntentItems(mine, c) : `<div class="mhint" style="padding:6px 10px">${t("Nothing can be done here yet.")}</div>`;
  if (which === "add") menu.innerHTML = html;
  else { $("pj-music").hidden = $("pj-clean").hidden = true; $("pjfixintents").hidden = false; $("pjfixintents").innerHTML = html; }
  openPop(menu, btn, "right");
}
let INTENT = null;  // the intent whose parameters the sheet asks for: {it, clip}
function pjIntent(id, at) {  // at: {track, values} for an Add task whose place is known (the chapter's strip gives it)
  const it = (PJ.intents || []).find(x => x.id === id); if (!it) return;
  if (pjNoModel(it)) return findModel(it.task, {still: () => !!PJ.id, run: async () => { await pjIntents(PJ.sel); pjIntent(id, at); }});
  const c = PJ.sel && pjClip(PJ.sel);
  INTENT = {it, clip: it.needs === "clip" && c ? c.id : null, values: {...((at && at.values) || {})}, track: (at && at.track) || null, todo: (at && at.todo) || null};
  if (!(it.params || []).length) return pjIntentPlan();
  intentRender(); openSheet("intentsheet");
  $("intentbody").querySelector("input, textarea, select")?.focus();
}
const PJ_LANGS = ["zh", "en", "ja", "ko", "fr", "de", "es", "it", "pt", "ru"];
function pjLangs(p) {  // the languages a language picker offers: the parameter's own, else those the models in use speak, else common ones
  if (Array.isArray(p.choices) && p.choices.length) return p.choices.map(x => typeof x === "string" ? x : x.value);
  const have = new Set(); Object.values(PJ.caps || {}).forEach(c => (c && c.languages || []).forEach(l => have.add(l)));
  return have.size ? [...have] : PJ_LANGS;
}
function intentRender() {  // the parameters' fields; what was entered stays when the language changes
  const {it, values} = INTENT;
  $("intenttitle").textContent = loc(it.title).replace(/…$/, ""); $("intentabout").textContent = loc(it.about);
  $("intentmodels").innerHTML = it.task ? modelsLink(it.task, it.plugin && it.plugin.name ? t("Model: {name}", {name: it.plugin.name}) : t("Models…")) : "";
  $("intentstatus").textContent = ""; $("intentstatus").classList.remove("warn");
  const picker = it.models?.length ? `<div><div class="lbl-top"><label for="intent-provider">${t("Model for this run")}</label></div>
    <select class="field" id="intent-provider"><option value="">${t("Auto")}</option>${it.models.map(m =>
      `<option value="${esc(m.id)}"${m.id === INTENT.provider ? " selected" : ""}>${esc(pjChoiceName(it.models, m))}</option>`).join("")}</select></div>` : "";
  $("intentbody").innerHTML = picker + (it.params || []).map(p => {
    const id = "ip-" + p.name, v = values[p.name] ?? p.value ?? p.default ?? "", lab = `<div class="lbl-top"><label for="${esc(id)}">${esc(loc(p.label) || p.name)}</label></div>`;
    if (p.type === "longtext") return `<div>${lab}<textarea class="field" id="${esc(id)}" rows="4" data-p="${esc(p.name)}">${esc(v)}</textarea></div>`;
    if (p.type === "number") return `<div>${lab}<input class="field num" type="number" id="${esc(id)}" data-p="${esc(p.name)}" value="${esc(v)}" style="width:120px"
        ${p.min != null ? `min="${+p.min}"` : ""} ${p.max != null ? `max="${+p.max}"` : ""} step="${p.step != null ? +p.step : "any"}"></div>`;
    if (p.type === "lang") return `<div>${lab}<select class="field" id="${esc(id)}" data-p="${esc(p.name)}">${pjLangs(p).map(l => `<option value="${esc(l)}"${l === v ? " selected" : ""}>${esc(langName(l))}</option>`).join("")}</select></div>`;
    if (p.name === "pitch_mode" && it.id === "change-voice") {
      const mode = v || (+values.pitch_shift ? "manual" : "preserve");
      const labels = {preserve: t("Preserve original key"), match: t("Match reference pitch"), manual: t("Manual shift")};
      return `<div>${lab}<select class="field" id="ip-pitch_mode" data-p="pitch_mode" aria-describedby="pitch-help">
        ${p.choices.map(k => `<option value="${esc(k)}"${mode === k ? " selected" : ""}>${esc(labels[k])}</option>`).join("")}</select>
        <div id="pitch-help" class="small"></div></div>`;
    }
    if (p.type === "choice") return `<div>${lab}<select class="field" id="${esc(id)}" data-p="${esc(p.name)}">${(p.choices || []).map(x => { const cv = typeof x === "string" ? x : x.value;
        return `<option value="${esc(cv)}"${cv === v ? " selected" : ""}>${esc(typeof x === "string" ? x : loc(x.label) || cv)}</option>`; }).join("")}</select></div>`;
    if (p.type === "voice") return referenceField(p.name, lab);
    return `<div>${lab}<input class="field" id="${esc(id)}" data-p="${esc(p.name)}" value="${esc(v)}" autocomplete="off"></div>`;
  }).join("");
  const mode = $("ip-pitch_mode"), shift = $("intentbody").querySelector("[data-p=pitch_shift]");
  if (mode && shift && it.id === "change-voice") {
    const explain = () => {
      const manual = mode.value === "manual";
      shift.parentElement.hidden = shift.disabled = !manual;
      $("pitch-help").textContent = manual ? t("Shift the entire vocal. Positive values raise the pitch.")
        : mode.value === "match" ? t("One shift for the whole vocal. The backing track stays in its original key.")
        : t("Keep the original notes in tune with the backing track.");
    };
    mode.onchange = explain;
    explain();
  }
  for (const select of $("intentbody").querySelectorAll("#intent-provider, [data-p=lang]")) {
    select.onchange = () => {
      intentValues();
      const groups = Object.values(INTENT.references || {});
      if (!groups.some(list => list.length)) return;
      for (const list of groups) for (const ref of list) ref.review = true;
      intentRender();
      $("intentstatus").textContent = t("Review the reference for these settings.");
    };
  }
}
function intentValues() {
  INTENT.provider = $("intent-provider")?.value || "";
  $("intentbody").querySelectorAll("[data-p]").forEach(el => {
    const value = el.type === "number" ? (el.value === "" ? null : +el.value) : el.value;
    INTENT.values[el.dataset.p] = el.dataset.p === "pitch_shift" && el.disabled ? 0 : value;
  });
  return INTENT.values;
}
async function pjIntentPlan(e) {  // the plan for the intent, from the server; shown in the plan sheet, run as it is
  e && e.preventDefault();
  const {it, clip, track} = INTENT, params = $("intentsheet").open ? intentValues() : {...INTENT.values};
  if (Object.values(INTENT.references || {}).some(list => list.some(ref => ref.review))) {
    $("intentstatus").textContent = t("Review the reference for these settings.");
    $("intentstatus").classList.add("warn");
    return;
  }
  const empty = (it.params || []).find(p => (p.type === "longtext" || p.type === "voice") && p.required !== false && !String(params[p.name] ?? "").trim());
  if (empty && $("intentsheet").open) { $("intentstatus").textContent = t("Fill in {what} first.", {what: loc(empty.label) || empty.name}); $("intentstatus").classList.add("warn"); return; }
  let r;
  try { r = await pjApi("POST", pjUrl(`/intents/${encodeURIComponent(it.id)}/plan`), {...(clip ? {clip} : {}), ...(track ? {track} : {}), ...(INTENT.provider ? {model: INTENT.provider} : {}), params}); }
  catch (err) {
    if (!$("intentsheet").open) return toast(t("Could not make the plan: {err}", {err: err.message}), 6000);
    $("intentstatus").textContent = t("Could not make the plan: {err}", {err: err.message}); $("intentstatus").classList.add("warn"); return;
  }
  INTENT.values = params; $("intentsheet").close();  // kept: the plan is made again from them once a missing model is set up
  await pjCaps();
  const rows = pjPlanRows(r), todo = INTENT.todo;  // todo: what a template set up, no longer offered once this runs
  showPlan(rows, async () => { await pjRunPlan(r.plan, rows); if (todo) abTodoDone(todo.n, todo.i, true); }, () => pjIntentPlan());
}
function pjPlanRows(r, group) {  // a plan's preview as the plan sheet's rows (group: {group, gtitle} when it is one of several)
  const rows = (r.preview || []).map(x => ({what: loc(x.what), op: x.op, model: x.model ? x.model.name || pjModelName(x.model.id) : "", why: loc(x.why), missing: loc(x.missing), task: x.task, ...(group || {})}));
  if (r.runnable === false && rows.length && !rows.some(x => x.missing)) rows[rows.length - 1].missing = t("This plan cannot run yet.");
  return rows;
}
async function pjSeqNext(job) {  // the next plan of a sequence once one is done; false when none is started
  const seq = job.seq;
  seq.sts[seq.k] = job.st;
  if (job.st.state !== "done" || seq.k + 1 >= seq.items.length) return false;
  if (seq.project !== PJ.id) return false;  // another project was opened meanwhile: the rest does not run
  const showing = $("plansheet").open && PLAN && PLAN.job === job.id, it = seq.items[seq.k + 1];
  try { await pjRunPlan(it.plan, it.rows); } catch (e) { seq.err = e.message; return false; }
  seq.k++;
  if (PJ.job) { PJ.job.seq = seq; if (showing) PLAN.job = PJ.job.id; }
  pjJobShow();
  return true;
}
// ---- a speech clip made (again) from its words: one speak/1 step on that clip
const pjClipBusy = cid => { const job = pjJobHere(), st = job && job.st; return PJ.speaking === cid || !!(job && job.targets.some((x, k) => x === cid && !(st && st.steps[k] && PJ_DONE.includes(st.steps[k].state)))); };
// One debounce timer, one writer per project and clip. Keep unsaved words in
// memory across inspector redraws and project switches until saved or discarded.
const PJ_TEXT = new Map();
function pjTextEdit(cid, pid = PJ.id) { return PJ_TEXT.get(pid + "/" + cid); }
function pjUnsavedText() {
  for (const edit of PJ_TEXT.values()) if (edit.pid === PJ.id && pjClip(edit.cid)) return edit;
}
function pjText(cid, v) {
  if (PJ.textFor && (PJ.textPid !== PJ.id || PJ.textFor !== cid)) pjTextSave();
  const key = PJ.id + "/" + cid;
  const edit = PJ_TEXT.get(key) || {pid: PJ.id, cid, key};
  edit.text = v;
  edit.error = "";
  PJ_TEXT.set(key, edit);
  if (globalThis.kakapoDesktop) desktopChanged();
  pjTextStatus();
  clearTimeout(PJ.textT); Object.assign(PJ, {textFor: cid, textPid: PJ.id});
  PJ.textT = setTimeout(pjTextSave, 600);
}
function pjTextSave(edit = pjTextEdit(PJ.textFor, PJ.textPid)) {
  if (!edit || edit.pending) return edit?.pending;
  const {pid, cid, key} = edit;
  edit.error = "";
  async function write() {
    while (true) {
      const text = edit.text;
      try {
        await pjApi("PATCH", `/api/projects/${encodeURIComponent(pid)}/clips/${encodeURIComponent(cid)}`, {payload: {text}});
      } catch (e) {
        if (edit.text !== text) continue;
        edit.error = t("Could not save the change: {err}", {err: e.message});
        toast(edit.error, 5000);
        return;
      }
      const clip = pid === PJ.id && pjClip(cid);
      if (clip) clip.payload = {...clip.payload, text};
      if (edit.text !== text) continue;
      PJ_TEXT.delete(key);
      return;
    }
  }
  edit.pending = write().finally(() => {
    if (globalThis.kakapoDesktop) desktopChanged();
    edit.pending = null;
    if (PJ.textPid === pid && PJ.textFor === cid) {
      clearTimeout(PJ.textT);
      PJ.textFor = null;
    }
    pjTextStatus();
  });
  pjTextStatus();
  return edit.pending;
}
function pjDiscardText(cid) {
  const edit = pjTextEdit(cid);
  if (!edit?.error || edit.pending || PJ.sel !== cid) return;
  PJ_TEXT.delete(edit.key);
  if (globalThis.kakapoDesktop) desktopChanged();
  $("pjc-text").value = pjClip(cid).payload?.text ?? "";
  pjTextStatus();
}
async function pjSpeak(cid) {
  const pid = PJ.id, requested = pjTextEdit(cid)?.text ?? pjClip(cid)?.payload?.text;
  if (PJ.textFor === cid) await pjTextSave();
  else await pjTextEdit(cid)?.pending;
  if (pid !== PJ.id || cid !== PJ.sel || !(pjShown() || abClipSel()) || pjTextEdit(cid) || pjClipBusy(cid)) return;
  const c = pjClip(cid); if (!c || requested !== c.payload?.text || !requested?.trim()) return;
  const text = requested.trim();
  PJ.speaking = cid; renderInspector();
  try { await pjRunPlan([{op: "speak/1", clip: cid, args: {}}], [{what: t("Say “{name}”", {name: c.name || text.slice(0, 40)})}]); }
  catch (e) { toast(t("Could not run the plan: {err}", {err: e.message}), 6000); }
  PJ.speaking = null; renderInspector();
}
