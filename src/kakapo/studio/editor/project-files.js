// ---- licence and rights (docs/LICENSING.md): the project's policy, what fails it and what can be done, and which models made what
const PJ_POLICY = () => ({personal: [t("Personal use"), t("For your own listening, study and experiments: any model you have installed may be used.")],
  "commercial-safe": [t("Commercial-safe"), t("For audio you will sell or publish: only models whose licence allows it, checked for the registry, and recordings whose owner you have named.")],
  hosted: [t("Hosted service"), t("For running the studio as a service for others: what commercial-safe allows, and only models that may be served to others.")]});
let LIC = null;  // {project, report, summary, refused: the export's answer when it was refused, err}
async function openLicence(refused) {
  if (!PJ.p) return;
  if (!$("licsheet").open || !LIC || LIC.project !== PJ.id) LIC = {project: PJ.id};
  if (refused !== undefined) LIC.refused = refused;
  if (refused && refused.report) LIC.report = refused.report;
  if (!$("licsheet").open) { licRender(); openSheet("licsheet"); }
  pjCaps().then(() => { if ($("licsheet").open) licRender(); });
  try { Object.assign(LIC, await pjApi("GET", pjUrl("/licence"))); delete LIC.err; } catch (e) { LIC.err = e.message; }
  if (LIC.report && LIC.report.ok) LIC.refused = null;
  licRender();
}
function licRender() {
  const L = LIC || {}, rep = L.report, sum = L.summary, pol = (PJ.p && PJ.p.policy) || "personal", P = PJ_POLICY();
  const names = {}; Object.values(pjClips()).forEach(c => { names[c.id] = c.name || t("Clip"); });
  const clipBtn = cid => cid && pjClip(cid) ? `<button class="linkbtn" title="${esc(names[cid])}" onclick="licClip(${q(cid)})">${t("Select the Clip")}</button>` : "";
  let h = `<div><div class="lbl-top">${t("What the audio is for")}</div><div class="group" role="radiogroup">${Object.entries(P).map(([k, [title, line]]) => `<div class="gr">
      <label class="glabel" for="pol-${k}">${esc(title)}<span class="hint">${esc(line)}</span></label><input type="radio" name="pjpolicy" id="pol-${k}" value="${k}"${k === pol ? " checked" : ""} onchange="licPolicy(this.value)"></div>`).join("")}</div></div>`;
  const away = !!(PJ.p && PJ.p.remote), hosts = pjRemoteHosts();
  h += `<div><div class="lbl-top">${t("Where the models run")}</div><div class="group"><div class="gr"><label class="glabel" for="pjremote">${t("Allow Models That Run Somewhere Else")}
      <span class="hint">${esc(hosts.length ? t("When no model on this computer can do a step, a service you have set up may do it: the step's text and audio then leave this computer for {host}.", {host: tj(hosts)})
        : t("When no model on this computer can do a step, a service you have set up may do it: the step's text and audio then leave this computer."))}</span></label>
      <input class="switch" type="checkbox" role="switch" id="pjremote"${away ? " checked" : ""} onchange="licRemote(this.checked)"></div></div></div>`;
  if (L.err && !rep) h += `<div class="warn">${esc(t("Could not read the licence check: {err}", {err: L.err}))}</div>`;
  if (!rep) h += `<div class="empty"><span class="spin"></span></div>`;
  else {
    const f = rep.findings || [];
    h += `<div><div class="lbl-top">${t("Check")}</div>${L.refused ? `<div class="banner warn" style="margin-bottom:8px"><span class="msg">${esc(t("The export was not written."))} ${esc(loc(rep.message))}</span></div>` : ""}
      ${f.length ? `<div class="group pj-find">${f.map(x => `<div class="gr"><div class="msg">${esc(loc(x.message))} ${clipBtn(x.clip)}</div>
          ${(x.next || []).filter(n => n.action === "remake").map(n => `<div class="small">${esc(loc(n))}</div>`).join("")}
          <div class="inline">${(x.next || []).map(n => licNext(n)).join("")}</div></div>`).join("")}</div>`
        : `<div class="banner"><span class="msg">${ic("check")} ${esc(loc(rep.message))}</span></div>`}</div>`;
  }
  if (sum) {
    const U = sum.uses || {}, allowed = m => Object.keys(P).filter(p => m.allowed && m.allowed[p]).map(p => P[p][0]);
    const B = PJ_BASIS();
    h += `<div><div class="lbl-top">${t("Who made what")}</div>${(sum.models || []).length || (sum.sources || []).length || (sum.voices || []).length ? `<div class="group pj-lic">
      ${(sum.models || []).map(m => `<div class="gr"><b style="font-weight:500">${esc(m.name || pjModelName(m.plugin))}</b><span class="small" style="flex:0 1 auto">${esc(tn((m.clips || []).length, "made 1 clip", "made {n} clips"))}${(m.via_inputs || []).length ? " · " + esc(tn(m.via_inputs.length, "and what 1 clip was made from", "and what {n} clips were made from")) : ""}</span>
          <span class="small">${esc([m.licence && m.licence.weights, allowed(m).length ? t("allowed for: {uses}", {uses: tj(allowed(m))}) : t("allowed for none of the three uses")].filter(Boolean).join(" · "))}</span></div>`).join("")}
      ${(sum.sources || []).map(s => `<div class="gr"><b style="font-weight:500">${esc(s.name || s.artifact.slice(0, 12))}</b><span class="small" style="flex:0 1 auto">${esc(tn((s.clips || []).length, "a recording used by 1 clip", "a recording used by {n} clips"))}</span>
          <span class="small">${esc(t("Whose recording: {basis}", {basis: B[(s.rights || {}).basis || "unknown"] || ""}))}</span></div>`).join("")}
      ${(sum.voices || []).map(v => `<div class="gr"><b style="font-weight:500">${esc(voiceName(v.voice))}</b><span class="small" style="flex:0 1 auto">${esc(tn((v.clips || []).length, "a voice that speaks 1 clip", "a voice that speaks {n} clips"))}</span>
          <span class="small">${esc(t("Whose voice: {basis}", {basis: voiceBasis(v.rights)}))}</span></div>`).join("")}</div>`
      : `<div class="small">${t("Nothing in this project has audio yet.")}</div>`}
      <div class="small" style="margin-top:8px;line-height:1.5">${Object.keys(P).map(p => `${esc(P[p][0])}: ${esc(U[p] ? (U[p].ok ? t("allowed") : tn(U[p].clips.length, "1 clip may not be used", "{n} clips may not be used")) : "")}`).join(" · ")}</div></div>`;
  }
  h += `<p class="small" style="margin:0;line-height:1.5">${esc(loc((rep && rep.note) || (sum && sum.note)) || t("These are engineering rules about recorded licence facts, not legal advice."))}</p>`;
  setHtml($("licbody"), h);
}
function licNext(n) {  // a button for what can be done next: the policy, an attestation, whose recording it is
  if (n.action === "policy") return `<button class="btn" title="${esc(loc(n))}" onclick="licPolicy(${q(n.policy)})">${esc(t("Set to {use}", {use: (PJ_POLICY()[n.policy] || [n.policy])[0]}))}</button>`;
  if (n.action === "attest") return `<button class="btn" title="${esc(loc(n))}" onclick="licAttest(${q(n.condition)}, ${q(loc(n))})">${t("Attest…")}</button>`;
  if (n.action === "rights" && n.artifact) return `<select class="field" title="${esc(loc(n))}" aria-label="${t("Whose Recording")}" onchange="if (this.value) pjSetRights(${q(n.artifact)}, this.value, '')">
      <option value="">${t("Say whose recording…")}</option>${Object.entries(PJ_BASIS()).filter(([k]) => k !== "unknown").map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join("")}</select>`;
  if (n.action === "voice" && n.voice) return `<select class="field" title="${esc(loc(n))}" aria-label="${t("Whose Voice")}" onchange="if (this.value) setVoiceRights(${q(n.voice)}, this.value)">
      <option value="">${t("Say whose voice…")}</option>${Object.entries(PJ_BASIS()).filter(([k]) => k !== "unknown").map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join("")}</select>`;
  return "";
}
function licClip(cid) { $("licsheet").close(); pjSelect(cid); if (!document.body.classList.contains("insp")) toggleInspector(); $("pjtl").querySelector(`[data-cid="${CSS.escape(cid)}"]`)?.scrollIntoView({block: "nearest", inline: "center"}); }
async function licPolicy(policy) {
  if (!PJ.p || PJ.p.policy === policy) return;
  try { await pjApi("PATCH", pjUrl(), {policy}); } catch (e) { toast(t("Could not save the change: {err}", {err: e.message}), 5000); }
  await pjLoad(); openLicence(null);
}
const pjRemoteHosts = () => [...new Set((PJ.plugs || []).map(x => (x.remote && x.remote.host) || (x.state && x.state.remote && x.state.remote.host)).filter(Boolean))];  // when the server names them
async function licRemote(on) {
  if (!PJ.p || !!PJ.p.remote === on) return;
  try { await pjApi("PATCH", pjUrl(), {remote: on}); } catch (e) { toast(t("Could not save the change: {err}", {err: e.message}), 5000); }
  await pjLoad(); licRender();
}
async function licAttest(condition, sentence) {
  if (!await ask(t("Attest to this condition?"), `${sentence} ${t("The project keeps what you attested, with the date. This is your own statement; the studio cannot check it.")}`, t("Attest"))) return;
  try { await pjApi("PATCH", pjUrl(), {attest: [condition]}); } catch (e) { toast(t("Could not save the change: {err}", {err: e.message}), 5000); }
  await pjLoad(); openLicence();
}
async function pjExport(format) {
  PJ.busy = t("Exporting…"); pjRender();
  try {
    const r = await pjApi("POST", pjUrl("/export"), {format});
    const side = r.licence_path ? r.licence_path.split("/").pop() : "";
    toast(side ? t("Exported: {path}. Beside it, {file} says which models made it and what it may be used for.", {path: r.path || r.url || "", file: side})
      : t("Exported: {path}", {path: r.path || r.url || ""}), side ? 8000 : 5000);
    if (r.url) { const a = document.createElement("a"); a.href = r.url; a.download = ""; document.body.appendChild(a); a.click(); a.remove(); }
  } catch (e) {
    if (e.status === 409 && e.body && (e.body.report || e.body.findings)) openLicence({detail: e.body.detail, report: e.body.report || {findings: e.body.findings, message: {en: e.message}}});
    else toast(t("Export failed: {err}", {err: e.message}), 6000);
  }
  PJ.busy = ""; pjRender();
}
function pjRelang() {  // the Projects sheets that are open, again in the new language
  if ($("plansheet").open && PLAN && PLAN.job) { $("planprog")._h = null; pjJobShow(); }
  if ($("intentsheet").open && INTENT) { intentValues(); intentRender(); }
  if ($("licsheet").open) licRender();
}
// ---- project files: one .vsproj file to keep or to move, a copy, and a file opened as a new project
function pjSaveFile(takes, expected) {
  if (!PJ.p) return;
  takes ||= $("save-chosen").checked ? "chosen" : "all";
  const query = expected ? "&expected=" + encodeURIComponent(expected) : "";
  const a = document.createElement("a"); a.href = pjUrl(`/archive?takes=${takes}` + query); a.download = ""; document.body.appendChild(a); a.click(); a.remove();
  $("savesheet").close(); toast(t("Saving {name} to a file…", {name: PJ.p.name}));
}
async function pjDuplicate(pid = PJ.id) {  // the open project, or one in the sidebar
  if (!pid) return;
  let p; try { p = await pjApi("POST", `/api/projects/${encodeURIComponent(pid)}/duplicate`, {}); } catch (e) { return toast(t("Could not duplicate the project: {err}", {err: e.message}), 5000); }
  await loadProjects(); openProject(p.id); toast(t("Duplicated as “{name}”", {name: p.name}));
}
async function pjOpenFile(f) {
  if (!f) return;
  $("newprojsheet").close();
  toast(t("Opening {name}…", {name: f.name}), 8000);
  const fd = new FormData(); fd.append("file", f);
  try {
    const r = await fetch("/api/projects/open-archive", {method: "POST", body: fd});
    if (!r.ok) throw srvError((await r.json().catch(() => ({}))).detail, r.statusText);
    const p = await r.json();
    await loadProjects(); openProject(p.id); toast(t("Opened “{name}”", {name: p.name}));
  } catch (e) { toast(t("{name} could not be opened: {err}", {name: f.name, err: e.message}), 6000); }
}
// ---- a chapter on the timeline (CONTRACTS §9.4): a book's chapter and Your own chapter open themselves, their lines locked,
// once they have lines; the sample chapter (kept in this browser) opens as a copy once a line has audio
function chCopyState() {  // [route, body, enabled, the sentence when it is not, whether it opens itself]
  const ch = abBook();
  if (ch) {
    const done = (ch.progress && ch.progress.done) || lines().filter(l => l.res).length;
    return [abUrl(ch, "/open"), {}, lines().length > 0 || done > 0, t("This chapter has no lines yet: split it first."), true];
  }
  const L = lines();
  return ["/api/own/project", {lines: L.map(({busy, pending, job, ...l}) => l), mode: MODE === "sample" ? "sample" : "own"}, L.some(l => l.res), t("Generate a line first.")];
}
const CH_OPEN = {  // the menu item: a book's chapter opens itself; the lines kept in this browser open as a copy
  own: () => [t("Open in Timeline"), t("This chapter as a project on the timeline: its lines are its Narration track, locked, to lay music and effects under them")],
  copy: () => [t("Open a Copy in Timeline"), t("A copy of this chapter's lines that have audio, as a project on the timeline, to lay music and effects under it")]};
function chMenu() {
  const [, , on, why, own] = chCopyState(), [label, tip] = CH_OPEN[own ? "own" : "copy"](), b = $("ch-timeline");
  b.lastChild.textContent = label; b.title = tip;
  b.disabled = !on; $("ch-timeline-hint").hidden = on; $("ch-timeline-hint").textContent = on ? "" : why;
  openPop($("chmoremenu"), $("chmore"), "right");
}
async function chOpenCopy() {
  const [url, body, on, , own] = chCopyState(); if (!on) return;
  if (!(await flushChapter())) return;
  const mine = MODE === "own";
  let r; try { r = await pjApi("POST", url, body); } catch (e) { return toast(t("Could not open the chapter in the timeline: {err}", {err: e.message}), 6000); }
  await loadProjects(); await openProject(r.project);
  if (own) return toast(mine ? t("Opened in the timeline. Its lines are locked there: change them in Your own chapter.")
    : t("Opened in the timeline. Its lines are locked there: change them in the book."), 4000);
  toast(r.skipped ? tn(r.skipped, "Opened a copy in the timeline. 1 line without audio was left out.", "Opened a copy in the timeline. {n} lines without audio were left out.")
    : t("Opened a copy in the timeline."), r.skipped ? 6000 : 3000);
}
$("projaddbtn").onclick = () => {  // New Project… (a server with projects), Open a Book…, New Chapter (a studio that keeps them)
  $("new-proj").hidden = PJ.list == null; $("new-own").hidden = !OWNS;
  $("draft-export").hidden = !ownLocal();
  $("draft-import").hidden = !OWNS;
  openPop($("newmenu"), $("projaddbtn"), "right");
};
$("newprojform").onsubmit = newProject;
$("newprojcancel").onclick = () => $("newprojsheet").close();
$("sidebtn4").onclick = () => toggleSidebar();
$("pjinspbtn").onclick = () => toggleInspector();
$("pjname").onchange = e => pjRename(e.target.value);
$("pjname").onkeydown = e => { if (e.key === "Enter") e.target.blur(); else if (e.key === "Escape") { e.target.value = PJ.p ? PJ.p.name : ""; e.target.blur(); } };
$("pjfiles").accept = PJ_ACCEPT;
$("pjfiles").onchange = e => { pjImport(e.target.files); e.target.value = ""; };
$("pjplay").onclick = () => pjToggle();
$("pjzin").onclick = () => pjZoom(1.5); $("pjzout").onclick = () => pjZoom(1 / 1.5);
$("pj-actions").onclick = () => pjIntentMenu("clip"); $("pjaddbtn").onclick = () => pjIntentMenu("add");
["pjfixmenu", "pjaddimenu"].forEach(id => $(id).addEventListener("click", e => { const b = e.target.closest("[data-intent]"); if (!b) return; if (id === "pjaddimenu") $(id).hidePopover(); pjIntent(b.dataset.intent); }));
$("intentform").onsubmit = pjIntentPlan; $("intentcancel").onclick = () => $("intentsheet").close();
$("planclose").onclick = $("plandone").onclick = () => $("plansheet").close(); $("planstop").onclick = () => pjStopJob();
$("pj-licence").onclick = () => openLicence(null); $("licdone").onclick = () => $("licsheet").close();
$("pj-save").onclick = () => { if (PJ.p) openSheet("savesheet"); }; $("savego").onclick = () => pjSaveFile(); $("savecancel").onclick = () => $("savesheet").close();
$("pj-dup").onclick = () => pjDuplicate();
$("openprojbtn").onclick = () => $("openprojfile").click();
$("openprojfile").onchange = e => { pjOpenFile(e.target.files[0]); e.target.value = ""; };
$("chmore").onclick = () => chMenu();
$("ch-timeline").onclick = () => { $("chmoremenu").hidePopover(); chOpenCopy(); };
$("pjexport").onclick = () => openPop($("pjexmenu"), $("pjexport"), "right");
$("pjmore").onclick = () => openPop($("pjmoremenu"), $("pjmore"), "right");
$("pj-music").onclick = () => pjStarter("music"); $("pj-clean").onclick = () => pjStarter("clean"); $("pj-split").onclick = () => pjSplit();
$("splitform").onsubmit = e => { e.preventDefault(); splitGo(); }; $("splitcancel").onclick = () => $("splitsheet").close();
$("splitbody").addEventListener("change", splitChange);
$("pj-wav").onclick = () => pjExport("wav"); $("pj-mp3").onclick = () => pjExport("mp3");
$("pj-del").onclick = () => pjDelete();
["pjfixmenu", "pjexmenu", "pjmoremenu", "pjaddmenu"].forEach(id => $(id).addEventListener("click", e => {
  const b = e.target.closest("button"); if (!b) return;
  $(id).hidePopover(); if (b.dataset.kind) (pjShown() ? pjAddTrack : abAddTrack)(b.dataset.kind);  // Add Track is also the chapter strip's
}));
$("plancancel").onclick = () => $("plansheet").close();
$("plango").onclick = () => runPlan();
$("pjtl").addEventListener("pointerdown", pjPointer);
$("pjtl").addEventListener("contextmenu", pjContext);
$("lines").addEventListener("contextmenu", lineContext);
$("pjctx").addEventListener("keydown", e => {
  if (e.metaKey || e.ctrlKey || e.altKey) return;
  // Let Escape dismiss the popover without clearing its selection. Delete
  // and line shortcuts also belong to the editor only when this menu is closed.
  e.stopPropagation();
  const menu = e.currentTarget, items = [...menu.querySelectorAll("button:not(:disabled)")];
  if (e.key === "ArrowRight" && e.target.dataset.do === "tools") return e.target.click();
  if (e.key === "ArrowLeft") return menu.querySelector('[data-do="back"]')?.click();
  if (!items.length || !["ArrowDown", "ArrowUp", "Home", "End"].includes(e.key)) return;
  e.preventDefault();
  const step = e.key === "ArrowUp" ? -1 : 1, index = (items.indexOf(e.target) + step + items.length) % items.length;
  items[e.key === "Home" ? 0 : e.key === "End" ? items.length - 1 : index].focus();
});
$("pjctx").addEventListener("click", e => {
  const b = e.target.closest("button"), c = CTX; if (!b || !c) return;
  $("pjctx").hidePopover();
  if (b.dataset.do === "copy") return chOpenCopy();
  if (c.source && (PJ.id !== c.project || pjClip(c.clip) !== c.source || (c.strip ? !abPj() : !pjShown()))) return;
  if (c.line && (c.chapter !== abBook() || lines()[c.index] !== c.line || !abChapterShown())) return;
  if (b.dataset.do === "tools" || b.dataset.do === "back") {
    const more = b.dataset.do === "tools";
    if (c.source) clipContextMenu(c, more);
    else if (c.line) lineContextMenu(c, more);
    if (!more) $("pjctx").querySelector('[data-do="tools"]')?.focus();
    return;
  }
  if (b.dataset.do === "line-play") { if (c.line?.res) play(c.index); return; }
  if (b.dataset.do === "line-edit") { if (c.line?.res) openEdit(c.index); return; }
  if (b.dataset.do === "assistant") {
    if (c.line) select(c.index, false);
    else if (c.source && !pjLocked(pjTrackOf(c.source))) pjSelect(c.clip);
    else return;
    const detail = {x: c.x, y: c.y, project: c.project, clip: c.clip, line: c.line ? c.index + 1 : undefined};
    window.dispatchEvent(new CustomEvent("studio:edit", {detail}));
    return;
  }
  if (c.clip && !pjClip(c.clip)) return;
  if (b.dataset.intent) { if (!c.clip) return pjAddAt(b.dataset.intent, c); pjSelect(c.clip); return pjIntent(b.dataset.intent); }
  if (b.dataset.do === "move-new") return pjMoveClip(c.clip, null);
  if (b.dataset.do === "clip-mute") return pjMuteClip(c.source);
  if (b.dataset.do === "listen") return pjListen(c.source);
  if (b.dataset.do === "solo-stems") return pjEditAudio("solo-stems");
  if (b.dataset.do === "cut-here") return pjEditAudio("split", {at: c.at});
  if (b.dataset.do === "merge-audio") return pjEditAudio("merge");
  if (b.dataset.do === "split") { pjSelect(c.clip); return pjSplit(); }
  if (b.dataset.do === "del") return pjDelClip(c.clip);
  if (b.dataset.do === "file") pjFileAt(c, b.dataset.kind);
});
$("pjfileat").onchange = e => {  // a file chosen for a place: on the Projects timeline, or on the chapter strip (pjFileAt)
  const d = e.target.dataset, at = d.at ? +d.at : undefined, files = [...e.target.files];  // a copy: clearing the input empties its own list
  if (d.strip) abImport(d.kind || "music", files, d.tid || null, at); else pjImport(files, d.tid || undefined, at);
  e.target.value = "";
};
pjDropZone($("projview"), () => !!PJ.p, (files, row, px) => pjImport(files, row ? row.dataset.tid : undefined, px == null ? undefined : Math.max(0, px / PJ.pps)));
pjOnResize($("pjtl"), () => { if (pjShown() && PJ.p) pjTimeline(); });
["pjtl", "abbody"].forEach(id => {
  const box = $(id);
  box.addEventListener("pointerdown", pjGrip);
  box.addEventListener("keydown", pjGripKey);
  box.addEventListener("pointermove", e => {
    const inner = e.target.closest(".pj-inner");
    if (inner && !e.buttons) inner.classList.toggle("near-head", pjOnHead(e, inner));
  });
  box.addEventListener("pointerleave", () => box.querySelector(".pj-inner")?.classList.remove("near-head"));
});
