// ---- chapters of your own (each one's text, lines, voices, settings and the audio made) are kept by the studio, as the
// chapters of a built-in book (books.OWN): their lines are their projects' Narration clips, as a book chapter's are, so
// each has the same strip, tracks, Open in Timeline and export. The sidebar lists them (OWNS), + adds one, a right click
// renames or deletes one; the toolbar's name field names the one on screen (not named: called by its first words). A
// studio without that book: the one chapter is kept in this browser, as before.
const OWN_BOOK = "000000000000";  // books.OWN
let OWNCH = null, ownWriter = null, OWNS = null, OWNOPEN = null, OWN_T = 0, ownRequest = 0;
const ownChap = () => OWNS && OWNCH ? OWNS.find(c => c.n === OWNCH.chapter.n) : null;
const ownTitle = c => (c && c.title) || t("New chapter");
const ownBusy = () => !!BUSY || LINES.own.some(l => l.busy || l.pending);  // its lines are being made in this page: it stays on screen
function saveOwn() {
  if (globalThis.kakapoDesktop) desktopChanged();
  clearTimeout(saveOwn.t);
  saveOwn.t = setTimeout(() => { if (OWNCH) { ownSend(); pref("ownsel", `${OWNCH.chapter.n}:${SEL.own}`); } else saveOwnHere(); }, 300);
}
function saveOwnHere() { try { localStorage.setItem("studio.own", JSON.stringify({text: $("src").value, lines: LINES.own, sel: SEL.own})); } catch (e) { /* storage off or full */ } }
function ownSend() {
  clearTimeout(saveOwn.t);
  return ownWriter.flush();
}
function ownSaved(j) {
  if (globalThis.kakapoDesktop) desktopChanged();
  OWN_T = Date.now() / 1000;
  const c = j.chapter && OWNS && OWNS.find(x => x.n === j.chapter.n);
  if (c && (c.title !== j.chapter.title || c.named !== j.chapter.named)) {
    Object.assign(c, {title: j.chapter.title, named: j.chapter.named});
    showTitle();
  } else renderSide();
}
function ownLocal() {  // what an older page kept in this browser (left there: an older studio still opens it)
  let o = null; try { o = JSON.parse(localStorage.getItem("studio.own") || "null"); } catch (e) { return null; }
  return o && Array.isArray(o.lines) ? o : null;
}
function ownLines(L) {  // a voice no longer in the bank: the narrator's, to be made again
  const have = new Set(INFO.voices.map(v => v.name));
  return L.map(l => {
    if (have.has(l.voice)) return l;
    const fallback = {...l, voice: INFO.narrator || ""};
    resetLineClips(fallback);
    return fallback;
  });
}
async function ownLoad(n, current = () => true) {  // a chapter of your own onto the screen (what was on screen is saved first by the caller)
  const request = ++ownRequest;
  let r; try { r = await api(`/api/books/${OWN_BOOK}/chapters/${n}`); } catch (e) { toast(e.message, 4000); return null; }
  if (request !== ownRequest || !current()) return null;
  if (ownWriter && !(await ownSend())) return null;
  if (request !== ownRequest || !current()) return null;
  OWNCH = {book: {id: OWN_BOOK, title: ""}, chapter: {n, title: ownTitle(r.chapter)}, todo: (r.chapter || {}).todo || [], cast: (r.chapter || {}).cast || null, target_s: (r.chapter || {}).target_s || null};
  $("src").value = r.text || "";
  LINES.own = ownLines(r.lines.map(l => ({...l, ref_id: l.ref_id ?? null, was: l.res ? l.res.path : null})));
  ownWriter = chapterWriter(OWNCH, "own", ownSaved);
  const [sn, si] = String(pref("ownsel") || "").split(":");
  SEL.own = +sn === n ? Math.min(+si || 0, Math.max(0, LINES.own.length - 1)) : 0;
  pref("ownch", n); box_reset();
  return r;
}
async function restoreOwn() {
  let b = null; try { b = await api(`/api/books/${OWN_BOOK}`); } catch (e) { b = null; }
  const r = b && Array.isArray(b.chapters) && b.chapters.length ? (OWNS = b.chapters, OWN_T = +b.updated || 0, await ownLoad((OWNS.find(c => c.n === +pref("ownch")) || OWNS[0]).n)) : null;
  if (!r) {  // a studio that does not keep them: this browser keeps the one
    OWNS = OWNCH = null;
    const o = ownLocal(); if (!o) return;
    $("src").value = o.text || ""; LINES.own = ownLines(o.lines);
    SEL.own = Math.min(o.sel || 0, Math.max(0, LINES.own.length - 1));
    return;
  }
  const o = OWNS.length === 1 && !r.lines.length && !(r.text || "").trim() && !pref("ownmoved") ? ownLocal() : null;
  if (o && (o.lines.length || (o.text || "").trim())) {  // the first time: what this browser kept moves to the studio, once
    $("src").value = o.text || ""; LINES.own = ownLines(o.lines);
    SEL.own = Math.min(o.sel || 0, Math.max(0, LINES.own.length - 1));
    if (await ownSend()) { pref("ownmoved", "1"); toast(t("Your own chapter is now kept by the studio.")); }
    return;
  }
  pref("ownmoved", "1");
}
async function ownOpen(n) {  // a row of the sidebar: that chapter on screen
  if (OWNCH && OWNCH.chapter.n === n) return setMode("own");
  if (ownBusy()) return toast(t("Stop generating first: this chapter's lines are being made in this page."), 4000);
  const current = beginNavigation();
  if ((OWNCH && !(await ownSend())) || !current()) return;
  stopPlayAll(); PLAYER.pause();
  if (await ownLoad(n, current) && current()) setMode("own");
}
async function ownAdd() {  // + : a new, empty chapter, its paste box open
  if (ownBusy()) return toast(t("Stop generating first: this chapter's lines are being made in this page."), 4000);
  const current = beginNavigation();
  if ((OWNCH && !(await ownSend())) || !current()) return;
  let b; try { b = await pjApi("POST", `/api/books/${OWN_BOOK}/chapters`, {}); } catch (e) { return toast(t("Could not make a new chapter: {err}", {err: e.message}), 5000); }
  OWNS = b.chapters; OWN_T = Date.now() / 1000;
  if (!current()) return renderSide();
  OWNOPEN = true; stopPlayAll(); PLAYER.pause();
  if (await ownLoad(b.added, current) && current()) { setMode("own"); showCompose(true); $("src").focus(); return true; }
}
async function ownRename(n, v) {  // "": called by its first words again
  const c = OWNS && OWNS.find(x => x.n === n); if (!c) return;
  v = v.replace(/\s+/g, " ").trim();
  if (v !== (c.named ? c.title : "")) {
    try { OWNS = (await pjApi("PATCH", `/api/books/${OWN_BOOK}/chapters/${n}`, {title: v})).chapters; OWN_T = Date.now() / 1000; }
    catch (e) { toast(t("Could not rename the chapter: {err}", {err: e.message}), 5000); }
    if (OWNCH && OWNCH.chapter.n === n) OWNCH.chapter.title = ownTitle(ownChap());
  }
  showTitle();
}
async function ownDelete(n, expected = null) {
  const c = OWNS && OWNS.find(x => x.n === n); if (!c) return;
  const here = OWNCH && OWNCH.chapter.n === n;
  if (here && ownBusy()) return toast(t("Stop generating first: this chapter's lines are being made in this page."), 4000);
  if (!await ask(t("Delete the chapter “{name}”?", {name: ownTitle(c)}), t("Its lines and its Music and Sounds are deleted. Exported files are kept."), t("Delete"), true)) return;
  if (expected && (!here || OWNCH?.chapter.n !== n || OWNCH !== abBook() || !abChapterShown() || ownBusy() ||
      ownWriter?.pending || ownWriter?.dirty())) return bookProposalChanged();
  const suffix = expected ? "?expected=" + encodeURIComponent(expected) : "";
  if (here) { clearTimeout(saveOwn.t); await ownWriter.pending; }  // no save of it still on its way
  try { OWNS = (await pjApi("DELETE", `/api/books/${OWN_BOOK}/chapters/${n}` + suffix)).chapters; OWN_T = Date.now() / 1000; }
  catch (e) { return toast(t("Could not delete the chapter: {err}", {err: e.message}), 5000); }
  if (!here && OWNS.some(x => OWNCH && x.n === OWNCH.chapter.n)) return showTitle();
  ownWriter = OWNCH = null;
  stopPlayAll(); PLAYER.pause();
  if (await ownLoad(OWNS[0].n)) { if (MODE === "own") setMode("own"); else showTitle(); }
}
async function loadSample() {  // the sample chapter belongs to the audiobook's voices: other banks have none
  const s = await api("/api/sample");
  LINES.sample = s.lines.map(l => ({...l, ref_id: null, res: null}));
  $("subtitle").dataset.sample = s.title || ""; $("subtitle").dataset.n = s.lines.length;
  $("tab-sample").style.display = s.lines.length ? "" : "none";
  if (!s.lines.length && MODE === "sample") {
    // Update the chapter fallback without navigating away from a project.
    if (abChapterShown()) return displayChapter("own");
    MODE = "own";
  }
  showTitle();
}
const voiceName = v => v === "NARRATOR" ? t("Narrator") : v;
function voiceMeta(v) {
  return (v.name === INFO.narrator && v.name !== "NARRATOR" ? t("narrator") + " · " : "")
    + (v.designed ? `${t("designed")}${v.designed.flag && v.designed.flag.length ? " (" + t("check it") + ")" : ""} · ${tn(v.refs, "1 clip", "{n} clips")}${v.designed.title ? " · " + v.designed.title : v.designed.extra ? " · " + t("shared extra") : ""}`
      : v.custom ? `${t("added")} · ${tn(v.refs, "1 clip", "{n} clips")} · ${v.castable ? t("cast automatically") : t("cast by hand")}`
      : (v.minutes != null ? t("{n} min of data", {n: v.minutes >= 10 ? Math.round(v.minutes) : v.minutes}) + " · " : "") + tn(v.refs, "1 clip", "{n} clips") + (v.added ? " " + t("({n} added)", {n: v.added}) : ""))
    + (v.rights && v.rights.basis === "unknown" ? " · " + t("basis not stated") : "")
    + (v.preset ? " · " + t("as {voice}", {voice: presetLabel(v.preset)}) : "");  // a model of its own voices: the one it speaks in
}
// on what basis a voice made from someone's recording is used (docs/LICENSING.md): the scheme of an imported recording
// (PJ_BASIS), kept with the voice in its bank; a designed voice is no one's recording
const voiceBasis = r => (r || {}).basis === "designed" ? t("Designed") : PJ_BASIS()[(r || {}).basis || "unknown"] || r.basis;
function fillBasis(sel, value) {  // the menu of bases in the Add a Voice and Build sheets, in the language shown
  const v = value ?? sel.value ?? "unknown";
  sel.innerHTML = Object.entries(PJ_BASIS()).map(([k, label]) => `<option value="${k}"${k === v ? " selected" : ""}>${esc(label)}</option>`).join("");
}
async function setVoiceRights(voice, basis, note) {
  const v = INFO.voices.find(x => x.name === voice);
  if (note == null) note = (v && v.rights && v.rights.note) || "";
  try { const r = await api("/api/voice/rights", {voice, basis, note}); if (v) v.rights = r.rights; }
  catch (e) { toast(t("Could not save the change: {err}", {err: e.message}), 5000); }
  renderCast();
  if (REFS_VOICE === voice && $("refsheet").open) fillRights(voice);
  if ($("licsheet").open) openLicence();
}
function fillRights(voice) {  // the clip sheet's row: whose voice this is
  const v = INFO.voices.find(x => x.name === voice), r = (v && v.rights) || {basis: "unknown"};
  if (!v) return setHtml($("mrights"), "");
  if (r.basis === "designed") return setHtml($("mrights"), `<div class="kv" style="grid-template-columns:auto minmax(0, 1fr)"><span>${t("Whose Voice")}</span><span>${t("Designed")}<span class="small"> · ${t("made from a description: no one's recording")}</span></span></div>`);
  setHtml($("mrights"), `<div class="small" style="line-height:1.5">${esc(r.basis === "unknown" ? t("No one has said on what basis this voice is used. Audio made with it can be used commercially only once you have.") : t("You said this voice is: {basis}.", {basis: voiceBasis(r)}))}</div>
    <div class="kv" style="grid-template-columns:auto minmax(0, 1fr)"><label for="mbasis">${t("Whose Voice")}</label><select class="field" id="mbasis" onchange="setVoiceRights(${q(voice)}, this.value, $('mnote').value)">
        ${Object.entries(PJ_BASIS()).map(([k, label]) => `<option value="${k}"${k === r.basis ? " selected" : ""}>${esc(label)}</option>`).join("")}</select>
      <label for="mnote">${t("Note")}</label><input class="field" id="mnote" maxlength="2000" value="${esc(r.note || "")}" placeholder="${t("Who recorded it, the licence, where the consent is kept")}"
        onchange="setVoiceRights(${q(voice)}, $('mbasis').value, this.value)" onkeydown="if (event.key === 'Enter') this.blur()"></div>`);
}
const avatar = (v, who = v) => `<span class="av" aria-hidden="true" style="background:radial-gradient(circle at 30% 25%, rgba(255,255,255,.5), rgba(255,255,255,0) 60%), ${color(v)}">${esc([...(who === "NARRATOR" ? t("Narrator") : String(who || "?"))][0])}</span>`;  // the voice's colour, the initial of who speaks
function renderCast() {
  $("castn").textContent = INFO.voices.length || "";
  $("designbtn").hidden = $("designvoice2").hidden = !INFO.design_offered;
  renderBank();
  studioUI.refresh("cast");
}
function renderBank() {
  const b = INFO.bank, label = n => n === b.default ? t("Audiobook (default)") : n;
  $("bank").innerHTML = b.banks.map(n => `<option value="${esc(n)}" ${n === b.current ? "selected" : ""}>${esc(label(n))}</option>`).join("");
  $("bank-del").style.display = $("bank-del-sep").style.display = b.current === b.default ? "none" : ""; $("bank-save").disabled = !INFO.voices.length;
  $("bank-hidden").innerHTML = b.hidden.length ? `${esc(t("{n} removed: {names}", {n: b.hidden.length, names: tj(b.hidden.map(voiceName))}))} · <button class="link" onclick="restoreVoices()">${t("Restore")}</button>` : "";
  const pick = INFO.voices.length > 0 && !INFO.voices.some(v => v.name === "NARRATOR");  // a bank with a NARRATOR voice needs no choice
  $("narr-row").style.display = pick ? "" : "none";
  if (pick) $("narr").innerHTML = INFO.voices.map(v => `<option value="${esc(v.name)}" ${v.name === INFO.narrator ? "selected" : ""}>${esc(v.name)}</option>`).join("");
}
