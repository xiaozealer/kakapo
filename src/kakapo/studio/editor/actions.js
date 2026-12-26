let ALERT = null;
function ask(title, msg, yes, destructive) {  // a macOS-style alert; resolves true for the default button
  $("alerttitle").textContent = title; $("alertmsg").textContent = msg;
  const b = $("alertyes"); b.textContent = yes; b.className = "btn " + (destructive ? "danger" : "primary");
  openSheet("alert"); $(destructive ? "alertno" : "alertyes").focus();
  return new Promise(res => { ALERT = res; });
}
$("alertyes").onclick = () => $("alert").close("yes"); $("alertno").onclick = () => $("alert").close("no");
$("alert").addEventListener("close", () => { if (ALERT) { ALERT($("alert").returnValue === "yes"); ALERT = null; } $("alert").returnValue = ""; });

$("tab-sample").onclick = () => setMode("sample"); $("tab-own").onclick = () => setMode("own");
const newShut = () => { if ($("newmenu").matches(":popover-open")) $("newmenu").hidePopover(); };  // (the Mac app's File menu presses these with it shut)
$("new-proj").onclick = () => { newShut(); openSheet("newprojsheet"); $("newprojname").focus(); };
$("new-book").onclick = () => { newShut(); bookFile(); };
$("new-tpl").onclick = () => { newShut(); openTemplates(); };
$("tplcancel").onclick = () => $("tplsheet").close();
$("tplgrid").onclick = e => { const b = e.target.closest("[data-tpl]"); if (b && !b.disabled) tplStart(b.dataset.tpl); };
// ---- templates (templates/*.toml): ready starts beside opening a book. The server makes each one, filled in; the
// built-in two (an audiobook from a book, an empty project) are the New menu's own entries.
let TEMPLATES = null;  // the server's list; [] when it has none
async function openTemplates() {
  $("tplstatus").textContent = ""; $("tplgrid").innerHTML = `<span class="spin"></span>`; openSheet("tplsheet");
  try { TEMPLATES = (await api("/api/templates")).templates || []; } catch (e) { TEMPLATES = TEMPLATES || []; }  // read each time: what is set up changes
  tplRender();
}
function tplRender() {
  const tile = (id, icon, title, about, note = "") => `<button class="tpl" data-tpl="${esc(id)}">${ic(icon)}<b>${esc(title)}</b><span>${esc(about)}</span>${note}</button>`;
  const need = x => {  // what it needs of the models here: set up already, or the one set-up it starts with
    const miss = (x.needs || []).filter(y => !y.ready); if (!(x.needs || []).length) return "";
    if (!miss.length) return `<small>${esc(t("Ready: its models are set up"))}</small>`;
    const can = miss.filter(y => y.id);
    const mb = can.reduce((a, y) => a + (y.download_mb || 0), 0);
    return `<small class="need">${esc(can.length ? (mb ? t("Sets up {names} first ({size})", {names: tand(can.map(y => y.name)), size: gb(mb)}) : t("Sets up {names} first", {names: tand(can.map(y => y.name))}))
      : t("Needs {kinds}", {kinds: tj(miss.map(y => KIND_WORDS()[y.kind] || y.kind))}))}</small>`;
  };
  const can = x => x.start === "script" ? !!OWNS : PJ.list != null;
  $("tplgrid").innerHTML = tile(":book", "book", t("Audiobook"), t("Open a book (EPUB, TXT, DOCX, PDF and more): its chapters split into lines, each character with a voice."))
    + (TEMPLATES || []).filter(can).map(x => tile(x.id, x.icon, loc(x.title), loc(x.about), need(x))).join("")
    + (PJ.list != null ? tile(":empty", "tracks", t("Empty Project"), t("A timeline of your own: import audio or video, and build it up from there.")) : "");
  $("tplgrid").querySelector("button")?.focus({preventScroll: true});
}
async function tplStart(id) {
  if (id === ":book") { $("tplsheet").close(); return bookFile(); }
  if (id === ":empty") { $("tplsheet").close(); openSheet("newprojsheet"); return $("newprojname").focus(); }
  const x = (TEMPLATES || []).find(y => y.id === id); if (!x) return;
  if (x.start === "script") {
    if (ownBusy()) return toast(t("Stop generating first: this chapter's lines are being made in this page."), 4000);
    if (OWNCH && !(await ownSend())) return;
  }
  $("tplgrid").querySelectorAll("button").forEach(b => b.disabled = true);
  $("tplstatus").innerHTML = `<span class="spin"></span>${esc(t("Making {name}…", {name: loc(x.title)}))}`;
  let r; try { r = await pjApi("POST", `/api/templates/${encodeURIComponent(id)}?lang=${LANG === "zh" ? "zh" : "en"}`, {}); }
  catch (e) { $("tplstatus").textContent = t("Could not make {name}: {err}", {name: loc(x.title), err: e.message}); return $("tplgrid").querySelectorAll("button").forEach(b => b.disabled = false); }
  $("tplsheet").close();
  if (r.start === "script") {
    OWNS = r.chapters; OWN_T = Date.now() / 1000; OWNOPEN = true; pref("ownopen", "1"); stopPlayAll(); PLAYER.pause();
    if (await ownLoad(r.chapter)) { setMode("own"); showCompose(true); }
  } else { await loadProjects(); await openProject(r.project); }
  toast(loc(x.next), 9000);
  const kinds = (x.needs || []).map(y => y.kind);
  if (kinds.length) needKinds(kinds, loc(x.title));  // what it needs that is not here yet: one set-up, offered now
}
$("new-own").onclick = () => { newShut(); OWNOPEN = true; pref("ownopen", "1"); ownAdd(); };
$("projlist").oncontextmenu = e => {  // a chapter of your own: Rename, Delete Chapter… · a project: Rename, Duplicate, Delete Project… · a book: Chapters…, Delete Book…
  const p = e.target.closest("[data-pid]");
  if (p) { e.preventDefault(); $("pjsidemenu").dataset.pid = p.dataset.pid; return openPopAt($("pjsidemenu"), e.clientX, e.clientY); }
  const bk = e.target.closest("[data-bid]");
  if (bk) { e.preventDefault(); $("bksidemenu").dataset.bid = bk.dataset.bid; return openPopAt($("bksidemenu"), e.clientX, e.clientY); }
  const b = e.target.closest(".ownrow"); if (!b) return;
  e.preventDefault(); $("ownmenu").dataset.n = b.dataset.n; openPopAt($("ownmenu"), e.clientX, e.clientY);
};
$("bks-open").onclick = () => { $("bksidemenu").hidePopover(); openBookSheet($("bksidemenu").dataset.bid); };
$("bks-del").onclick = () => { $("bksidemenu").hidePopover(); bookDelete($("bksidemenu").dataset.bid); };
// ⌘⌫ (or Delete) deletes the project or book row clicked last, as in the Finder, after asking. WebKit (Safari,
// Kakapo.app) does not focus a button that is clicked, and opening the project draws the row again, so the row is
// remembered from the press, until anything else is pressed; a row reached with Tab is the focused one
let PJ_SIDE = null;  // {pid} or {bid}
const sideRow = el => el.closest && el.closest("#projlist [data-pid], #projlist [data-bid]");
const sideOf = r => r.dataset.pid ? {pid: r.dataset.pid} : {bid: r.dataset.bid};
document.addEventListener("pointerdown", e => { const r = sideRow(e.target); PJ_SIDE = r ? sideOf(r) : null; }, true);
document.addEventListener("keydown", e => {
  if (!(e.key === "Delete" || (e.key === "Backspace" && e.metaKey)) || e.altKey || e.ctrlKey) return;
  const row = sideRow(e.target), it = row ? sideOf(row) : PJ_SIDE;
  if (!it || (!row && e.target.closest && e.target.closest("input, textarea, select, [contenteditable]"))) return;
  if (document.querySelector("dialog[open]")) return;
  e.preventDefault(); e.stopPropagation(); PJ_SIDE = null;
  if (it.pid) pjDelete(it.pid); else bookDelete(it.bid);
}, true);
const pjSidePid = () => { $("pjsidemenu").hidePopover(); return $("pjsidemenu").dataset.pid; };
$("pjs-rename").onclick = async () => {
  const pid = pjSidePid(); await openProject(pid);
  if (PJ.id === pid) { $("pjname").focus(); $("pjname").select(); }
};
$("pjs-dup").onclick = () => pjDuplicate(pjSidePid());
$("pjs-del").onclick = () => pjDelete(pjSidePid());
$("own-rename").onclick = async () => {
  const n = +$("ownmenu").dataset.n; $("ownmenu").hidePopover();
  if (!OWNCH || OWNCH.chapter.n !== n || MODE !== "own") await ownOpen(n);
  if (OWNCH && OWNCH.chapter.n === n && MODE === "own") { $("ownname").focus(); $("ownname").select(); }
};
$("own-del").onclick = () => { $("ownmenu").hidePopover(); ownDelete(+$("ownmenu").dataset.n); };
$("ownname").onchange = e => { if (OWNCH) ownRename(OWNCH.chapter.n, e.target.value); };
$("ownname").onkeydown = e => { if (e.key === "Enter") e.target.blur(); else if (e.key === "Escape") { const c = ownChap(); e.target.value = c && c.named ? c.title : ""; e.target.blur(); } };
$("composebtn").onclick = () => showCompose($("composebtn").getAttribute("aria-expanded") !== "true");
$("m-speech").onchange = e => pickModel("speech", e.target.value);
$("m-llm").onchange = e => pickModel("llm", e.target.value);
$("m-assistant").onchange = e => pickModel("assistant", e.target.value);
$("m-reviewer").onchange = e => pickModel("reviewer", e.target.value);
$("unload").onclick = unloadModels; $("unload2").onclick = unloadModels;
$("direct").onclick = directAll; $("split").onclick = split; $("genall").onclick = genAll; $("playall").onclick = playAll; $("export").onclick = exportMp3;
$("activitybtn").onclick = () => { loadModels(); openPop($("modelpop"), $("activity"), "center"); };
$("speech-settings").onclick = () => { $("modelpop").hidePopover(); openSetup(null, "speech"); };
$("setupbtn").onclick = () => { $("modelpop").hidePopover(); openSetup(); };
function closeSettings() {
  const sheet = $("setupsheet");
  if (!sheet.open) return true;
  if (!sheet.dispatchEvent(new Event("cancel", {cancelable: true}))) return false;
  sheet.close();
  return true;
}
$("setupdone").onclick = closeSettings;
$("pldownload").onclick = () => plugLicenceGo(); $("plcancel").onclick = () => $("pluglicsheet").close();
$("plhfagain").onclick = () => PLUGLIC && plugLicence(PLUGLIC.plugin, PLUGLIC.then);
$("palinkform").onsubmit = e => { e.preventDefault(); plugAddCheckLink(); };
$("palink").oninput = () => plugAddReset();
$("plugaddsheet").addEventListener("cancel", e => { if (plugAdding) e.preventDefault(); });
$("padir").onchange = e => { plugAddFolder(e.target.files); e.target.value = ""; };
$("pazip").onchange = e => { plugAddZip(e.target.files[0]); e.target.value = ""; };
$("hubform").onsubmit = e => { e.preventDefault(); hubSearch(); }; $("hubdone").onclick = () => $("hubsheet").close();
$("pago").onclick = () => plugAddGo(); $("pacancel").onclick = () => $("plugaddsheet").close();
$("hubsheet").addEventListener("close", () => { if (!$("hubsheet").open) { hubQuery?.abort(); studioUI.views.clear($("hubknown")); } });
$("plugaddsheet").addEventListener("close", plugAddForget);
$("setupsheet").addEventListener("close", () => { studioUI.views.clear($("setuplist")); setupClosed(); loadModels(); });


$("bankmenubtn").onclick = () => openPop($("bankmenu"), $("bankmenubtn"), "right");
$("bankmenu").addEventListener("click", e => { if (e.target.closest("button")) $("bankmenu").hidePopover(); });
$("sidebtn").onclick = toggleSidebar; $("inspbtn").onclick = toggleInspector; $("inspclose").onclick = toggleInspector;
$("mclose").onclick = () => $("refsheet").close();
$("mrec").onclick = () => { $("refsheet").close(); openAdd("record", null, REFS_VOICE); };
$("mfiles").onclick = () => { $("refsheet").close(); openAdd("files", null, REFS_VOICE); };
document.querySelectorAll("dialog:not([role=alertdialog])").forEach(d => {  // a click outside a sheet closes it, as Esc does
  const outside = e => { const r = d.getBoundingClientRect(); return e.target === d && (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom); };
  let down = false;
  d.addEventListener("pointerdown", e => { down = outside(e); });
  d.addEventListener("click", e => { if (down && outside(e)) d.id === "addsheet" ? closeAdd() : d.close(); down = false; });
});
$("main").addEventListener("scroll", () => $("toolbar").classList.toggle("scrolled", $("main").scrollTop > 2), {passive: true});
$("src").addEventListener("input", saveOwn);
$("src").addEventListener("keydown", e => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); e.stopPropagation(); split(); } });
