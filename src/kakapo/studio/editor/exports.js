// ---- Exports: every exported MP3 in one place (the server's exports.py). An export is a copy of its lines: a book's
// chapter leads back to the chapter, where the lines are edited and exported again, and while one plays the line being
// said can be opened there.
const EX = {data: null, q: "", id: null, lines: {}, line: -1, busy: null, renaming: null};
const exAll = () => EX.data ? [...EX.data.books.flatMap(b => b.items), ...(EX.data.projects || []).flatMap(g => g.items), ...EX.data.other] : [];
// a group (a book, a project, the other exports) folds to its heading; which are folded is kept for the next visit
const exFolded = () => { try { return new Set(JSON.parse(pref("exfold") || "[]")); } catch (e) { return new Set(); } };
function exFold(key) { const f = exFolded(); f.has(key) ? f.delete(key) : f.add(key); pref("exfold", JSON.stringify([...f])); renderExports(); }
const exProjName = g => ((PJ.list || []).find(x => x.id === g.project.id) || {}).name || g.project.name || t("Untitled");
const exFind = id => exAll().find(e => e.id === id);
const exStem = e => e.name.replace(/\.mp3$/i, "");
const fileSize = n => n >= 1048576 ? t("{n} MB", {n: Math.round(n / 1048576)}) : t("{n} KB", {n: Math.max(1, Math.round(n / 1024))});
const exDate = s => new Date(1000 * s).toLocaleString(LANG === "zh" ? "zh-CN" : "en-US", {month: "short", day: "numeric", hour: "2-digit", minute: "2-digit"});
const exKind = () => ({chapter: t("your chapter"), edited: t("edited audio"), speak: t("command line")});
const exShown = () => document.body.classList.contains("exportsmode");
const exRevealLabel = folder => !(EX.data && EX.data.reveal) ? t("Copy Path") : folder ? t("Show Folder") : /Mac/.test(navigator.platform) ? t("Show in Finder") : t("Show in Folder");
async function loadExports() {
  try { EX.data = await api("/api/exports"); } catch (e) { if (exShown()) toast(t("Could not read the exports: {err}", {err: e.message}), 5000); return; }
  if (EX.id && !exFind(EX.id)) exStop();
  $("cnt-exports").textContent = exAll().length || "";
  if (exShown()) renderExports();
}
function openExports() {
  beginNavigation();
  pjLeave(); stopPlayAll(); PLAYER.pause();
  document.body.classList.add("exportsmode");
  ["tab-sample", "tab-own"].forEach(id => $(id).removeAttribute("aria-current")); $("tab-exports").setAttribute("aria-current", "page"); renderSide();
  if (narrow()) setSidebar(false);
  renderExports(); loadExports();
}
function exLeave() {
  if (!exShown()) return;
  $("explayer").pause(); EX.renaming = null;
  document.body.classList.remove("exportsmode"); $("tab-exports").removeAttribute("aria-current");
}
function renderExports() {
  const all = exAll();
  $("excount").textContent = all.length ? tn(all.length, "1 file · {size}", "{n} files · {size}", {size: fileSize(all.reduce((s, e) => s + e.bytes, 0))}) : "";
  EX.line = -1;  // the line shown under the player is drawn again with the list
  studioUI.refresh("exports");
}
function exPlay(id) {
  const a = $("explayer"), e = exFind(id); if (!e) return;
  if (EX.id === id) { if (a.paused) a.play().catch(() => {}); else a.pause(); return; }
  stopPlayAll(); PLAYER.pause();
  EX.id = id; a.src = e.url;
  a.play().catch(err => { if (err.name !== "AbortError") toast(t("Could not play it: {err}", {err: err.message}), 4000); });
  if (e.lines && !(id in EX.lines)) api(`/api/exports/${id}/lines`).then(r => { EX.lines[id] = r.lines; exShowTime(); }).catch(() => { EX.lines[id] = null; });
  renderExports();
}
function exStop() { const a = $("explayer"); a.pause(); a.removeAttribute("src"); a.load(); EX.id = null; }
function exSeek(v) { const a = $("explayer"); if (isFinite(a.duration)) a.currentTime = v; exShowTime(); }
function exShowTime() {  // the player's place, and under it the line being said, which opens in its chapter
  const a = $("explayer"), pos = $("ex-pos"), box = $("ex-line");
  if (!pos || !EX.id) return;
  const dur = isFinite(a.duration) ? a.duration : 0;
  pos.max = dur || 1; pos.value = a.currentTime; $("ex-t").textContent = clock(a.currentTime); $("ex-d").textContent = clock(dur);
  const L = EX.lines[EX.id];
  if (!L || !L.length) { box.hidden = true; return; }
  let i = 0; while (i + 1 < L.length && L[i + 1].start <= a.currentTime + 0.05) i++;
  if (i === EX.line && !box.hidden) return;
  EX.line = i; box.hidden = false;
  box.innerHTML = `<span class="who">${esc(t("Line {n}", {n: i + 1}))}${L[i].voice ? " · " + esc(voiceName(L[i].voice)) : ""}</span><span class="tx">${esc(L[i].text)}</span>
    <button class="btn" title="${t("Open the chapter at this line, where it can be edited or generated again")}" onclick="exOpen(${q(EX.id)}, ${i})">${ic("pencil")}${t("Edit This Line")}</button>`;
}
async function exOpen(id, line) {
  const e = exFind(id); if (!e || e.kind !== "book") return;
  await openChapter(e.book, e.chapter);
  if (line != null && MODE === "book" && BOOKCH && BOOKCH.chapter.n === e.chapter && lines().length) select(Math.min(line, lines().length - 1), true);
}
async function exAgain(id) {
  const e = exFind(id); if (!e || EX.busy) return;
  EX.busy = id; renderExports();
  try { await api(`/api/books/${e.book}/chapters/${e.chapter}/export`, {}); toast(t("Exported “{name}” again", {name: exStem(e)})); if (EX.id === id) exStop(); delete EX.lines[id]; }
  catch (err) { toast(/no audio yet/.test(err.raw || "") ? t("{err}. Open the chapter and generate them, then export.", {err: err.message}) : t("Export failed: {err}", {err: err.message}), 6000); }
  EX.busy = null; await loadExports(); renderExports();
}
function exMenu(id, btn) {
  const e = exFind(id), m = $("exmenu"); if (!e) return;
  m.innerHTML = (e.kind === "book" ? `<button role="menuitem" onclick="exDo('open', ${q(id)})">${ic("book")}${t("Open Chapter")}</button>` : "")
    + (e.kind === "project" && (PJ.list || []).some(x => x.id === e.project) ? `<button role="menuitem" onclick="exMenuClose(); openProject(${q(e.project)})">${ic("tracks")}${t("Open Project")}</button>` : "")
    + `<button role="menuitem" onclick="exDo('reveal', ${q(id)})">${ic("folder")}${exRevealLabel()}</button>`
    + (e.rename ? `<button role="menuitem" onclick="exDo('rename', ${q(id)})">${ic("pencil")}${t("Rename")}</button>` : "")
    + `<hr><button role="menuitem" class="destructive" onclick="exDo('delete', ${q(id)})">${ic("trash")}${t("Delete…")}</button>`;
  openPop(m, btn, "right");
}
function exMenuClose() { try { $("exmenu").hidePopover(); } catch (e) { /* already closed */ } }
async function exDo(what, id) {
  try { $("exmenu").hidePopover(); } catch (e) { /* already closed */ }
  const e = exFind(id); if (!e) return;
  if (what === "open") return exOpen(id);
  if (what === "reveal") return exReveal({id}, e.file);
  if (what === "rename") { EX.renaming = id; renderExports(); const i = $("ex-name"); if (i) { i.focus(); i.select(); } return; }
  const name = e.kind === "book" ? exStem(e) : e.title;
  if (!(await ask(t("Delete “{title}”?", {title: name}), e.kind === "book" ? t("The MP3 is removed. The chapter, its lines and their audio stay, and it can be exported again.") : e.kind === "project" ? t("The file is removed. The project stays, and it can be exported again.") : t("The MP3 is removed. This cannot be undone."), t("Delete"), true))) return;
  try {
    const r = await fetch("/api/exports/" + encodeURIComponent(id), {method: "DELETE"}); if (!r.ok) throw srvError((await r.json().catch(() => ({}))).detail, r.statusText);
    if (EX.id === id) exStop();
    if (e.kind === "book" && BOOKCH && BOOKCH.book.id === e.book && BOOKCH.chapter.n === e.chapter) BOOKCH.export_url = null;  // the open chapter has no MP3 now
    toast(t("Deleted “{name}”", {name}));
  } catch (err) { toast(t("Could not delete: {err}", {err: err.message}), 5000); }
  loadExports();
}
async function exReveal(what, path) {  // in the file manager of the computer the studio runs on; from another computer, the path
  if (EX.data && EX.data.reveal) { try { await api("/api/exports/reveal", what); return; } catch (e) { /* asked from another computer */ } }
  try { await navigator.clipboard.writeText(path); toast(t("Path copied: {path}", {path}), 4000); } catch (e) { toast(path, 6000); }
}
function exNameKey(ev) { if (ev.key === "Enter") { ev.preventDefault(); ev.target.blur(); } else if (ev.key === "Escape") { EX.renaming = null; renderExports(); } }
async function exRename(id, title) {
  if (EX.renaming !== id) return;
  EX.renaming = null; title = title.trim();
  const e = exFind(id);
  if (e && title && title !== e.title) {
    try { await api(`/api/exports/${id}/rename`, {title}); if (EX.id === id) exStop(); }  // the file has another name now, and so another address
    catch (err) { toast(t("Could not rename: {err}", {err: err.message}), 5000); }
    return loadExports();
  }
  renderExports();
}
$("tab-exports").onclick = () => openExports();
$("sidebtn3").onclick = () => toggleSidebar();
$("exsearch").oninput = e => { EX.q = e.target.value; renderExports(); };
["timeupdate", "durationchange", "seeked"].forEach(k => $("explayer").addEventListener(k, exShowTime));
["play", "pause", "ended"].forEach(k => $("explayer").addEventListener(k, () => { if (exShown()) renderExports(); }));
