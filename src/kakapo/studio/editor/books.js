// ---- books: an ebook's chapters (books.py). A chapter's lines are saved on the server after every change and its audio is
// made by a server job, so a reload, a pause, a failure or a restart loses nothing: running the job again goes on from there.
let BOOKS = [], BOOK_WORKFLOWS = [], BOOK = null, BOOKCH = null, BJOB = null, BSEL = null, bookWriter = null, BSAVE_T = null, BJOB_SEEN = "";
const TINTS = ["#5e5ce6", "#bf5af2", "#ff375f", "#ff9f0a", "#30b0c7", "#34c759", "#0a84ff", "#ac8e68"];
const coverHtml = (b, size = "") => b.cover_square || b.cover
  ? `<img class="cover ${size}" src="${esc(b.cover)}" alt="" loading="lazy">`
  : `<span class="cover ${size}" style="background:${TINTS[[...b.title].reduce((a, c) => a + c.charCodeAt(0), 0) % TINTS.length]}" aria-hidden="true">${esc(tileText(b.title))}</span>`;
function tileText(s) {  // a book without a cover: its first characters (Chinese), or the initials of its first words (Latin)
  if (/[\u3400-\u9fff]/.test(s)) return [...s.replace(/\s/g, "")].slice(0, 4).join("");
  const words = s.split(/\s+/).filter(w => w && !/^(the|a|an|and|of|le|la|les|der|die|das)$/i.test(w));
  return (words.length ? words : s.split(/\s+/)).slice(0, 2).map(w => w[0].toUpperCase()).join("");
}
const hours = s => s >= 3600 ? t("{n} h", {n: (s / 3600).toFixed(1)}) : s > 0 && s < 60 ? t("{n} min", {n: 1}) : t("{n} min", {n: Math.round(s / 60)});
const stLabel = () => ({new: t("not started"), split: t("split, no audio yet"), partial: t("in progress"), done: t("done"), failed: t("has failed lines")});
const bookJobHere = () => BJOB && BJOB.state === "running" && BOOKCH && BJOB.book === BOOKCH.book.id && (BJOB.chapter === BOOKCH.chapter.n
  || (BJOB.chapter == null && (BJOB.chapters === "remaining" || (BJOB.chapters || [])[0] === BOOKCH.chapter.n)));  // a job just started has no chapter yet
function chStatus(c) {
  const p = c.progress || {}, run = BJOB && BJOB.state === "running" && BOOK && BJOB.book === BOOK.id && BJOB.chapter === c.n;
  const pct = p.lines ? Math.round(100 * p.done / p.lines) : 0;
  return `<span class="st ${run ? "run" : p.state || "new"}" style="--p:${pct}%" title="${esc(run ? t("being worked on") : stLabel()[p.state || "new"])}" aria-hidden="true"></span>`;
}
async function loadBooks({restore = false} = {}) {
  try { const r = await api("/api/books"); BOOKS = r.books; BOOK_WORKFLOWS = r.workflows || []; $("book-file").accept = r.accept; BJOB = r.job; } catch (e) { return; }
  const last = restore && !workspaceRequest && !BOOK && (pref("bookch") || "").split(":");
  if (last && last.length === 2 && BOOKS.some(b => b.id === last[0])) {
    renderSide();
    return openChapter(last[0], +last[1]);
  }
  const book = BOOK;
  if (book) {
    let updated;
    try { updated = await api("/api/books/" + book.id); } catch (e) { updated = null; }
    if (BOOK === book) BOOK = updated;
  }
  renderSide();
}
const ownUnfolded = () => OWNOPEN ?? pref("ownopen") !== "0";  // My Chapters: unfolded unless folded last
function renderSide() {
  $("tab-own").style.display = OWNS ? "none" : "";
  $("projn").textContent = BOOKS.length + Number(!!OWNS) + (PJ.list || []).length || "";
  studioUI.refresh("library");
}
function toggleOwn() {
  OWNOPEN = !ownUnfolded();
  pref("ownopen", OWNOPEN ? "1" : "0");
  renderSide();
  if (OWNOPEN && OWNCH && MODE !== "own") ownOpen(OWNCH.chapter.n);
}
async function toggleBook(bid) {
  const current = beginNavigation();
  if (BOOK && BOOK.id === bid) { BOOK = null; return renderSide(); }
  let book;
  try { book = await api("/api/books/" + bid); } catch (e) { if (current()) toast(e.message, 4000); return; }
  if (!current()) return;
  BOOK = book;
  renderSide();
  const c = BOOK.chapters.find(c => c.include && c.progress.state !== "done") || BOOK.chapters.find(c => c.include);
  if (c && !(MODE === "book" && BOOKCH && BOOKCH.book.id === bid)) openChapter(bid, c.n);
}
// the sheet: opening a file (with its upload progress), then the chapters to review
function bookFile() { $("book-file").value = ""; $("book-file").click(); }
$("book-file").onchange = e => { const f = e.target.files[0]; if (f) uploadBook(f); };
function uploadBook(file) {
  BOOK = null; BSEL = null; $("bk-up").hidden = false; $("bk-listbox").hidden = true; $("bk-simp").hidden = true;
  $("bk-title").value = file.name; $("bk-meta").textContent = `${(file.size / 1048576).toFixed(1)} MB`; $("bk-cover").innerHTML = "";
  $("bk-uptxt").textContent = t("Uploading…"); $("bk-upbar").style.width = "0"; $("bk-open").disabled = $("bk-del").disabled = true; $("bk-note").textContent = "";
  openSheet("booksheet");
  const x = new XMLHttpRequest(), fd = new FormData(); fd.append("file", file);
  x.upload.onprogress = e => { if (e.lengthComputable) { $("bk-upbar").style.width = (100 * e.loaded / e.total) + "%"; if (e.loaded === e.total) $("bk-uptxt").innerHTML = working(t("Reading the book: its chapters, cover and text…")); } };
  x.onload = () => {
    let r = {}; try { r = JSON.parse(x.responseText); } catch (e) {}
    if (x.status !== 200) { $("bk-uptxt").textContent = t("This book could not be opened: {err}", {err: ts(r.detail || x.statusText)}); $("bk-upbar").style.width = "0"; return; }
    $("bk-up").hidden = true; BOOK = r; BSEL = (r.chapters.find(c => c.include) || r.chapters[0] || {}).n; renderBookSheet(); loadBooks();
  };
  x.onerror = () => { $("bk-uptxt").textContent = t("The upload failed: is the studio still running?"); };
  x.open("POST", "/api/books"); x.send(fd);
}
async function openBookSheet(bid) {
  try { BOOK = await api("/api/books/" + bid); } catch (e) { return toast(e.message, 4000); }
  BSEL = BOOKCH && BOOKCH.book.id === bid ? BOOKCH.chapter.n : (BOOK.chapters.find(c => c.include) || {}).n;
  $("bk-up").hidden = true; renderBookSheet(); openSheet("booksheet");
}
function renderBookSheet() {
  const b = BOOK, tt = b.totals;
  $("bk-cover").innerHTML = coverHtml(b, "huge"); $("bk-title").value = b.title;
  $("bk-meta").textContent = [b.author, b.format, tn(b.chapters.length, "1 chapter", "{n} chapters"), t("{n} characters read", {n: tt.chars.toLocaleString()}), t("about {h} of audio", {h: hours(tt.est_s)})].filter(Boolean).join(" · ");
  $("bk-simp").hidden = !b.traditional; $("bk-simpsw").checked = !!b.simplify;
  $("bk-casting").value = b.casting || "recorded";
  [...$("bk-casting").options].forEach(o => { o.disabled = o.value !== "recorded" && !b.can_design && o.value !== b.casting; });
  $("bk-casthint").textContent = {recorded: t("Each new character gets the voice of the bank that suits them best, even one another character speaks with."),
    fit: t("Only a voice of the character's gender and age that no other main character has. When none fits, a voice is designed for them; minor characters share one per gender and age."),
    design: t("Every character with 3 or more lines gets a voice designed for them; the others as with fitting voices.")}[$("bk-casting").value]
    + (b.can_design ? "" : " " + t("Designing voices needs Breeze TTS 2 (Models)."));
  $("bk-listbox").hidden = false; $("bk-open").disabled = $("bk-del").disabled = false;
  $("bk-count").textContent = `${t("Chapters")} · ${t("{k} of {n} read", {k: tt.chapters, n: b.chapters.length})}`;
  const f = $("bk-search").value.trim().toLowerCase();
  setHtml($("bk-list"), b.chapters.map((c, k) => (f && !c.title.toLowerCase().includes(f)) ? "" : `<div class="bkrow${c.n === BSEL ? " sel" : ""}${c.include ? "" : " off"}" role="option" aria-selected="${c.n === BSEL}"
      onclick="if (!event.target.closest('input,button')) { BSEL = ${c.n}; renderBookSheet(); }" ondblclick="if (!event.target.closest('input,button')) bookOpenSel()">
      <input type="checkbox" ${c.include ? "checked" : ""} aria-label="${esc(t("Read {title}", {title: c.title}))}" title="${t("Read this chapter")}" onchange="bookPatch({chapters: [{n: ${c.n}, include: this.checked}]})">
      <span class="n">${k + 1}</span>
      <input class="bk-ct" value="${esc(c.title)}" aria-label="${t("Title of chapter {n}", {n: k + 1})}" spellcheck="false" onfocus="BSEL = ${c.n}" onchange="bookPatch({chapters: [{n: ${c.n}, title: this.value}]})" onkeydown="if (event.key === 'Enter') this.blur()">
      <span class="small">${esc(t("{n} characters", {n: c.chars.toLocaleString()}))} · ~${hours(c.minutes * 60)}</span>${chStatus(c)}
      ${k + 1 < b.chapters.length ? `<button class="ib sm" title="${t("Join with the next chapter (both start over)")}" aria-label="${esc(t("Join {title} with the next chapter", {title: c.title}))}" onclick="bookMerge(${c.n})">${ic("plus")}</button>` : "<span></span>"}</div>`).join(""));
}
$("bk-casting").onchange = () => bookPatch({casting: $("bk-casting").value});
async function bookPatch(change) {
  try {
    const r = await fetch("/api/books/" + BOOK.id, {method: "PATCH", headers: {"Content-Type": "application/json"}, body: JSON.stringify(change)});
    if (!r.ok) throw srvError((await r.json().catch(() => ({}))).detail, r.statusText);
    BOOK = await r.json();
  } catch (e) { return toast(t("Could not change the book: {err}", {err: e.message}), 4000); }
  renderBookSheet(); loadBooks();
  if (BOOKCH && BOOKCH.book.id === BOOK.id && change.simplify !== undefined) openChapter(BOOK.id, BOOKCH.chapter.n);
}
async function bookMerge(n) {
  const k = BOOK.chapters.findIndex(c => c.n === n), a = BOOK.chapters[k], b = BOOK.chapters[k + 1];
  if (!(await ask(t("Join “{a}” and “{b}”?", {a: a.title, b: b.title}), t("They become one chapter with the first title. Lines already split in either are split again (audio already made is reused when a line comes out the same)."), t("Join")))) return openSheet("booksheet");
  openSheet("booksheet");
  const bid = BOOK.id, ch = BOOKCH?.book.id === bid ? BOOKCH : null;
  const affected = ch && [n, b.n].includes(ch.chapter.n);
  if (affected && !(await flushChapter(ch))) return;
  try { BOOK = await api(`/api/books/${bid}/merge?n=${n}`, {}); } catch (e) { return toast(e.message, 4000); }
  if (BSEL === b.n) BSEL = n;
  renderBookSheet(); loadBooks();
  if (!ch || ch !== BOOKCH) return;
  if (affected) {
    // Both sets of lines were reset on the server. Neither may be saved back.
    forgetBookChapter();
    if (MODE === "book") await openChapter(bid, n);
  } else {
    ch.order = BOOK.chapters.map(c => c.n);
    renderBookHead();
  }
}
function forgetBookChapter() {
  beginNavigation();
  clearTimeout(BSAVE_T);
  clearTimeout(CHECKS_T); CHECKS_T = null;
  BOOKCH = bookWriter = null;
  LINES.book = [];
  pref("bookch", "");
}
function bookOpenSel() { const bid = BOOK.id, n = BSEL; $("booksheet").close(); if (n) openChapter(bid, n); }
$("bk-open").onclick = bookOpenSel; $("bk-done").onclick = () => $("booksheet").close();
$("bk-search").oninput = renderBookSheet;
$("bk-comparisons").onclick = async () => {
  const book = BOOK, button = $("bk-comparisons");
  if (!book || button.disabled) return;
  const url = "/api/books/" + encodeURIComponent(book.id) + "/comparisons";
  button.disabled = true;
  try {
    const {history} = await api(url);
    if (BOOK?.id !== book.id || !$("booksheet").open) return;
    studioUI.views.comparison({
      book: book.title, history,
      withdraw: async version => {
        const res = await fetch(url + "/" + encodeURIComponent(version), {method: "DELETE"});
        if (!res.ok) throw srvError((await res.json().catch(() => ({}))).detail, res.statusText);
      }
    });
  } catch (e) {
    if (BOOK?.id === book.id) $("bk-note").textContent = e.message;
  } finally {
    button.disabled = false;
  }
};
$("bk-title").onchange = e => bookPatch({title: e.target.value});
$("bk-simpsw").onchange = e => bookPatch({simplify: e.target.checked});
async function bookDelete(bid, expected = null) {  // its Chapters sheet, or its row in the sidebar (right-click, ⌘⌫); after asking
  const b = BOOK && BOOK.id === bid ? BOOK : (BOOKS || []).find(x => x.id === bid); if (!b) return;
  if ($("booksheet").open) $("booksheet").close();
  if (!(await ask(t("Delete “{title}”?", {title: b.title}), t("This permanently deletes the chapters, lines, exported MP3s, notes and saved comparisons. Cached audio and feedback logs, including likes and dislikes, remain."), t("Delete"), true))) return;
  if (expected && (BOOKCH?.book.id !== bid || BOOKCH !== abBook() || !abChapterShown() || BUSY ||
      BJOB?.state === "running" || bookWriter?.dirty() || bookWriter?.pending)) return bookProposalChanged();
  const suffix = expected ? "?expected=" + encodeURIComponent(expected) : "";
  try { await fetch("/api/books/" + encodeURIComponent(bid) + suffix, {method: "DELETE"}).then(async r => { if (!r.ok) throw srvError((await r.json().catch(() => ({}))).detail, r.statusText); }); } catch (e) { return toast(e.message, 5000); }
  if (BOOKCH && BOOKCH.book.id === bid) { forgetBookChapter(); setMode(LINES.sample.length ? "sample" : "own"); }
  if (BOOK && BOOK.id === bid) BOOK = null;
  loadBooks(); toast(t("Deleted {title}", {title: b.title}));
}
$("bk-del").onclick = () => bookDelete(BOOK.id);
// Keep the audio shown by a GET distinct from a later autosave at the same
// path. New speech comes with its own digest, before a chapter ID is assigned.
const displayedTakes = new WeakMap();
function bookChoices(ch, result) {
  ch.take_choices = result.take_choices;
  for (const line of result.lines || []) if (line.res) displayedTakes.set(line.res, result.take_choices?.[line.id]?.take);
}
// a chapter: its lines (with what the server made), the header with its steps and what to do next
async function openChapter(bid, n, current = () => true) {
  if (!current()) return;
  const selected = beginNavigation(current);
  if (BOOKCH && !(await flushChapter(BOOKCH))) return;
  if (!selected()) return;
  // Reloading the selected chapter can race a final edit. The second flush
  // saves that edit, but a response obtained before it still has the old text.
  const reloading = BOOKCH?.book.id === bid && BOOKCH.chapter.n === n;
  const before = reloading ? chapterBody("book") : null;
  let r, book = BOOK;
  try {
    r = await api(`/api/books/${bid}/chapters/${n}`);
    if (!selected()) return;
    if (!book || book.id !== bid) book = await api("/api/books/" + bid);
  } catch (e) { if (selected()) toast(e.message, 4000); return; }
  if (!selected()) return;
  // A user can keep editing the old chapter while the new one loads.
  if (BOOKCH && !(await flushChapter(BOOKCH))) return;
  if (!selected() || (reloading && before !== chapterBody("book"))) return;
  clearTimeout(CHECKS_T); CHECKS_T = null;
  BOOK = book;
  BOOKCH = r; LINES.book = r.lines.map(l => ({...l, ref_id: l.ref_id ?? null, was: l.res ? l.res.path : null})); SEL.book = 0; pref("bookch", `${bid}:${n}`);
  bookChoices(BOOKCH, r);
  bookWriter = chapterWriter(BOOKCH, "book", bookSaved); box_reset();
  $("bh-text").textContent = r.text; bhTextSum();
  setMode("book"); renderSide(); watchChecks(r.checking);
}
let CHECKS_T = null;
function watchChecks(n) {  // lines the page made itself (Play, Play All, Regenerate) are heard in the background: their marks arrive a moment later
  if (!n || CHECKS_T) return;
  const ch = BOOKCH;
  CHECKS_T = setTimeout(async () => {
    CHECKS_T = null;
    if (BOOKCH !== ch || MODE !== "book") return;
    let r; try { r = await api(`/api/books/${ch.book.id}/chapters/${ch.chapter.n}/checks`); } catch (e) { return; }
    if (BOOKCH !== ch) return;
    if (bookWriter.dirty()) return watchChecks(1);  // a change is on its way to the server: the keys are the saved lines', not these
    let changed = false;
    LINES.book.forEach(l => { const c = l.key && l.res && r.checks[l.key]; if (c && JSON.stringify(c) !== JSON.stringify(l.check)) { l.check = c; changed = true; } });
    if (changed) { render(); renderBookHead(); }
    watchChecks(r.checking);
  }, 1500);
}
const bhTextSum = () => { if (BOOKCH) $("bh-textsum").textContent = `${t("Chapter Text")} · ${t("{n} characters", {n: BOOKCH.text.length.toLocaleString()})}`; };
const box_reset = () => { $("lines").dataset.mode = ""; };  // the rows are built again for the new chapter
function bookSave() {
  if (MODE !== "book" || !BOOKCH) return;
  if (globalThis.kakapoDesktop) desktopChanged();
  clearTimeout(BSAVE_T);
  BSAVE_T = setTimeout(bookWriter.flush, 500);
}
function bookSaved(r) {
  if (globalThis.kakapoDesktop) desktopChanged();
  bookChoices(BOOKCH, r);
  if (r.characters) { BOOKCH.characters = r.characters; if ($("spksheet").open) renderSpeakers(); }
  if (r.progress) {
    const ch = BOOKCH, listed = BOOKS.find(b => b.id === ch.book.id);
    const item = BOOK?.id === ch.book.id && BOOK.chapters.find(c => c.n === ch.chapter.n);
    // The shelf and its expanded chapter list are separate snapshots. Update
    // both from this accepted save, without rescanning every book on each edit.
    if (item) {
      item.progress = r.progress;
      BOOK.totals.done = BOOK.chapters.filter(c => c.include && c.progress.state === "done").length;
      if (listed) listed.totals.done = BOOK.totals.done;
    } else if (listed && ch.chapter.include && ch.progress) {
      // The book may have been collapsed while a take was being generated.
      const delta = Number(r.progress.state === "done") - Number(ch.progress.state === "done");
      listed.totals.done = Math.max(0, Math.min(listed.totals.chapters, listed.totals.done + delta));
    }
    ch.progress = r.progress;
    if (r.progress.exported === null) ch.export_url = null;
    renderSide(); renderBookHead();
  }
  watchChecks(r.checking);
  abChanged(true);
}
function stepsHtml(h) {  // the step bar drawn again: its bars fill from where they were, a step just done shows its check
  const box = $("bh-steps"), was = [...box.children].map(c => [c.querySelector(".bar i")?.style.width, !!c.querySelector(".l .i")]);
  if (!setHtml(box, h) || !was.length) return;
  [...box.children].forEach((c, k) => {
    const bar = c.querySelector(".bar i"), [w, done] = was[k] || [];
    if (bar && w != null && w !== bar.style.width) move(bar, [{width: w}, {width: bar.style.width}], {duration: 450});
    if (!done && c.querySelector(".l .i")) popIn(c.querySelector(".l .i"));
  });
}
function renderBookHead() {
  if (MODE !== "book" || !BOOKCH) return;
  const ch = BOOKCH, b = ch.book, c = ch.chapter, L = LINES.book, p = ch.progress || {};
  // Keep the receipt while a manual timeline edit is active. Reverting the
  // change restores the download without another render or a chapter reload.
  const mix = abMixReady() && abBook() === ch && PJ.p.mix_revision;
  const download = mix && p.export_revision && mix !== p.export_revision ? null : ch.export_url;
  const k = ch.order.indexOf(c.n);
  $("bh-title").textContent = $("bh-title").title = c.title;
  $("bh-sub").textContent = $("bh-sub").title = b.title;
  $("bh-prev").disabled = k <= 0; $("bh-next").disabled = k < 0 || k >= ch.order.length - 1;
  const done = L.filter(l => l.res).length, failed = L.filter(l => !l.res && l.failed).length, flagged = L.filter(l => l.res && l.check && l.check.flag).length;
  $("bh-meta").textContent = [
    t("{n} characters", {n: c.chars.toLocaleString()}),
    L.length && !done ? tn(L.length, "1 line", "{n} lines") : "",
    done ? "" : t("~{h} of audio", {h: hours((c.minutes ?? c.chars / 4.3 / 60) * 60)}),
  ].filter(Boolean).join(" · ");
  const narr = INFO.narrator, unvoiced = [...new Set(L.filter(l => l.label && !["NARRATOR", "OTHER"].includes(l.label) && !INFO.voices.some(v => v.name === l.label) && (l.voice === narr || !l.voice)).map(l => l.label))];
  const directed = L.filter(l => l.sheet || l.delivery_id || l.words).length, here = bookJobHere(), j = here ? BJOB : null;
  // each step is a button that does it (again) while nothing runs here: the step after it is where its result goes on
  const idle = !here && !BUSY && !ch.exporting && !(BJOB && BJOB.state === "running");
  const step = (name, frac, label, now, wide, act, tip) => {
    const inner = `<div class="l"><span>${esc(name)}</span>${frac >= 1 ? ic("check") : `<span>${esc(label || "")}</span>`}</div><span class="bar"><i style="width:${Math.round(100 * Math.min(1, frac))}%"></i></span>`;
    const cls = `step${now ? " now" : ""}${wide ? " wide" : ""}`;
    return act && idle ? `<button type="button" class="${cls}" onclick="${act}" title="${esc(tip)}">${inner}</button>` : `<div class="${cls}">${inner}</div>`;
  };
  const genFrac = L.length ? done / L.length : 0, again = L.length > 0;
  stepsHtml(step(t("Split"), L.length ? 1 : (j && j.step === "split" && j.total ? j.done / j.total : 0), L.length ? "" : j && j.step === "split" ? t("splitting") : "", j && j.step === "split",
      false, again ? "bookResplit()" : "bookSplit()", again ? t("Split the chapter into lines again…") : t("Split into Lines"))
    + step(t("Voices"), L.length && !unvoiced.length ? 1 : 0, unvoiced.length ? t("{n} read by narrator", {n: unvoiced.length}) : "", j && (j.step === "cast" || j.step === "design"),
      false, again && "openSpeakers(); recastAll()", t("Cast everyone again…"))
    + step(t("Direct"), j && j.step === "direct" && j.total ? j.done / j.total : directed && L.length ? directed / L.length : 0, j && j.step === "direct" ? t("directing") : directed ? t("{k} of {n}", {k: directed, n: L.length}) : directFirst() ? t("with Generate") : t("optional"), j && j.step === "direct",
      false, again && "bookDirect()", directed ? t("Direct every line again…") : t("Direct every line"))
    + step(L.length ? t("Generate {k} / {n}", {k: done, n: L.length}) : t("Generate"), genFrac, j && j.step === "generate" && j.eta_s ? t("~{eta} left", {eta: hours(j.eta_s)}) : "", j && j.step === "generate", true,
      again && "bookGenerate()", allMade() ? t("Make every line again, as a new take…") : t("Generate the lines without audio"))
    + step(t("Export"), download ? 1 : 0, "", j && j.step === "export",
      false, again && done === L.length && "bookExport()", download ? t("Export the chapter again") : t("Export MP3")));
  let msg, btns = "", warn = false, paused = false;
  if (ch.exporting) msg = working(t("Exporting the chapter…"));  // Export (Again) on the page: the server joins and levels it
  else if (here) {
    msg = !j.step ? working(t("Starting…"))
        : j.step === "split" ? working(j.total ? t("Splitting into lines · {k} of {n} segments…", {k: j.done, n: j.total}) : t("Splitting into lines…"))
        : j.step === "cast" ? working(t("Casting {names}…", {names: (j.message || "").replace(/^casting /, "")}))
        : j.step === "design" ? working(t("Designing voices · {what}", {what: (j.message || "").replace(/^designing voices for /, "")}))
        : j.step === "direct" ? working(t("Directing the lines · {k} of {n}…", {k: j.done, n: j.total}))
        : j.step === "score" ? working(t("Scoring passage {k} of {n}…", {k: j.done + 1, n: j.total || "…"}))
        : j.step === "export" ? working(t("Exporting the chapter…"))
        : working(t("Generating line {k} · {done} of {n} done", {k: j.line != null ? j.line + 1 : "…", done, n: L.length}) + (j.eta_s ? " · " + t("about {h} left", {h: hours(j.eta_s)}) : ""));
    btns = `<button class="btn" data-book-pause onclick="bookPause(false)" title="${t("Stop after the line being generated; Resume goes on from there")}">${t("Pause")}</button><button class="btn" data-book-stop onclick="bookPause(true)" title="${t("Stop now, also the line being generated")}">${t("Stop")}</button>`;
  } else if (BJOB && BJOB.state === "running") {
    msg = esc(t("Another chapter is being worked on in the background ({what}).", {what: ts(BJOB.message || BJOB.step || "")}));
    btns = `<button class="btn" data-book-job onclick="showJobChapter()">${t("Show It")}</button><button class="btn" data-book-stop onclick="bookPause(true)">${t("Stop It")}</button>`;
  } else if (!L.length) {
    const failedJob = BJOB && BJOB.book === b.id && BJOB.state === "failed" && BJOB.chapter === c.n;
    msg = failedJob ? esc(t("Splitting stopped: {err}", {err: ts(BJOB.error)})) : p.split_partial ? t("Splitting stopped halfway; it goes on from the passage where it stopped.") : t("Split the chapter into lines to begin. Characters met in earlier chapters keep their voices.");
    warn = failedJob; btns = `<button class="btn primary" onclick="bookSplit()">${p.split_partial || failedJob ? t("Resume Splitting") : t("Split into Lines")}</button>`;
  } else if (done < L.length) {
    const left = L.length - done, stopped = BJOB && BJOB.book === b.id && BJOB.chapters && BJOB.chapters.includes(c.n) && ["paused", "failed"].includes(BJOB.state);
    msg = (stopped ? (BJOB.state === "failed" ? esc(t("Stopped: {err}.", {err: ts(BJOB.error)})) + " " : t("Paused.") + " ") : "")
      + esc(tn(left, "1 line of {all} without audio", "{n} lines of {all} without audio", {all: L.length})) + (failed ? " · " + t("{n} failed", {n: failed}) : "") + (flagged ? " · " + t("{n} to check", {n: flagged}) : "")
      + (unvoiced.length ? " · " + esc(t("{names} read by the narrator (Speakers… to choose)", {names: tj(unvoiced)})) : "");
    warn = !!failed || stopped && BJOB.state === "failed";
    paused = !!stopped;
    btns = `<button class="btn primary" onclick="bookGenerate()">${done || failed ? (failed && failed === left ? tn(failed, "Retry 1 Failed Line", "Retry {n} Failed Lines") : `${t("Resume")} · ${tn(left, "1 Line", "{n} Lines")}`) : tn(left, "Generate 1 Line", "Generate {n} Lines")}</button>`;
  } else {
    // The workspace already reports generated lines. Keep a separate banner only for information requiring attention.
    msg = flagged ? t("{k} to check. Listen to the marked lines where speech recognition heard different words.", {k: flagged}) : "";
    btns = download ? `<a class="btn" href="${esc(download)}" download>${ic("export")}${t("Download MP3")}</a><button class="btn" onclick="bookExport()">${t("Export Again")}</button>` : `<button class="btn primary" onclick="bookExport()">${ic("export")}${t("Export MP3")}</button>`;
  }
  if (idle && BOOK_WORKFLOWS.length && c.include !== false && !L.some(l => l.busy)) {
    const name = BOOK_WORKFLOWS.length === 1 ? BOOK_WORKFLOWS[0].title[LANG] : t("Book workflow");
    btns += `<button class="btn" onclick="bookProduction()">${ic("sparkles")}${esc(name)}…</button>`;
  }
  if (idle && done && !L.some(l => l.busy)) btns += `<button class="btn" onclick="reviewChapter()">${t("Review chapter")}</button>`;
  const rest = BOOK && BOOK.id === b.id ? BOOK.chapters.filter(x => x.include && x.progress.state !== "done" && x.n !== c.n).length : 0;
  const more = rest && !here ? `<button class="btn" onclick="bookRemaining()" title="${t("Split, cast, direct, generate and export every chapter that is read and not finished, one after another, in the background")}">${t("Remaining Chapters…")}</button>` : "";
  // Keep the setup controls visible until there is audio. A running job, a
  // warning or a paused chapter still gets its complete status and actions.
  const setup = !done || here, details = $("bh-details");
  const phase = `${b.id}/${c.n}/${setup ? "setup" : "audio"}`;
  if (details.dataset.phase !== phase) {
    details.dataset.phase = phase;
    details.open = !!setup;
    $("bh-text").parentElement.open = false;
  }
  const compact = !msg || (!setup && !paused && !warn && !flagged && !unvoiced.length && !ch.exporting && BJOB?.state !== "running");
  $("bookhead").classList.toggle("compact", compact);
  setHtml($("bh-more"), compact ? more : "");
  if (!compact) btns += more;
  $("bh-banner").classList.toggle("warn", warn);
  genAllTool();  // Stop while this chapter's job runs
  setHtml($("bh-banner"), (msg ? `<span class="msg">${msg}</span>` : "") + btns);
}
async function bookRun(chapters, steps, plan = null, workflow = undefined) {
  const ch = BOOKCH;
  if (!ch || !(await flushChapter(ch)) || ch !== abBook() || !abChapterShown()) return false;
  const expected = plan ? {chapters: plan.chapters, revision: plan.queueRevision} : undefined;
  try { BJOB = await api("/api/books/run", {book: ch.book.id, chapters, steps: workflow ? undefined : steps, default_refs: DEFAULT_REF, expected, workflow}); } catch (e) { toast(e.message, 5000); return false; }
  BJOB_SEEN = ""; renderBookHead(); renderSide(); pollBooksSoon(); return true;
}
function bookSplit() { if (!INFO.voices.length) return toast(t("This voice bank is empty: add a voice first"), 4000); bookRun([BOOKCH.chapter.n], ["split"]); }
async function bookResplit() {  // the chapter's lines are forgotten (their audio stays in the cache) and it is split again
  const ch = BOOKCH; if (!ch || bookJobHere()) return;
  if (!INFO.voices.length) return toast(t("This voice bank is empty: add a voice first"), 4000);
  if (!(await ask(t("Split the chapter again?"), t("The chat model finds its lines and speakers again. What was changed in its lines here (a line's voice, its direction, its text) is lost; characters keep their voices. A line that comes out the same keeps its audio."), t("Split Again"), true))) return;
  if (!(await flushChapter(ch)) || ch !== abBook() || !abChapterShown() || bookJobHere()) return;
  try { await api(`/api/books/${ch.book.id}/chapters/${ch.chapter.n}/reset`, {}); } catch (e) { return toast(e.message, 5000); }
  if (BOOKCH !== ch) return;
  LINES.book = []; SEL.book = 0; bookWriter = chapterWriter(BOOKCH, "book", bookSaved); render(); renderBookHead();
  bookSplit();
}
async function bookDirect() {  // Direct (the toolbar's), asking first when lines already have a direction
  const ch = BOOKCH, L = LINES.book, n = L.filter(l => l.sheet || l.delivery_id || l.words).length;
  if (n && !(await ask(t("Direct every line again?"), tn(n, "The director goes through the chapter again. The direction 1 line has now is replaced, and a line whose direction changes is generated again.", "The director goes through the chapter again. The directions {n} lines have now are replaced, and a line whose direction changes is generated again."), t("Direct Again")))) return;
  if (ch && ch === abBook() && L === lines() && abChapterShown() && !BUSY && !bookJobHere()) directAll();
}
async function bookGenerate() {
  const ch = BOOKCH;
  if (bookJobHere()) return bookPause(true);  // Generate All is Stop while it runs
  if (!LINES.book.length) return bookSplit();
  if (allMade() && !(await askRegenAll())) return;
  if (!ch || ch !== abBook() || !abChapterShown() || bookJobHere()) return;
  bookRun([ch.chapter.n], directFirst() ? ["direct", "generate", "export"] : ["generate", "export"]);
}
// Generate All directs the chapter first while none of its lines has audio: directing then remakes nothing. (A chapter
// directed by hand is left as it is by the job; one with audio made undirected keeps it: Direct does it on purpose.)
const directFirst = () => MODE === "book" && LINES.book.length > 0 && !LINES.book.some(l => l.res);
async function bookPause(stop) { try { BJOB = await api("/api/books/job/pause?stop=" + !!stop, {}); } catch (e) { return toast(e.message, 4000); } renderBookHead(); }
async function bookExport() {
  const ch = BOOKCH;
  if (ch.exporting || !(await flushChapter(ch))) return;
  const mix = await chapterMixChoice(ch);
  if (!mix || !(await flushChapter(ch)) || ch.exporting) return;
  ch.exporting = true;  // the banner says so while the chapter is joined and levelled (several seconds)
  renderBookHead();
  try {
    const r = await pjApi("POST", `/api/books/${ch.book.id}/chapters/${ch.chapter.n}/export`, {mix});
    if (mix === "narration" && r.mix !== mix) throw new Error(t("This version cannot export narration separately."));
    if (mix === "current") {
      ch.export_url = r.url;
      ch.progress = {...ch.progress, export_revision: r.mix_revision};
      if (ch === abBook() && abMixReady() && r.mix_revision && PJ.p.mix_revision !== r.mix_revision) await pjLoad();
    }
    ch.exporting = false; renderBookHead();
    const a = document.createElement("a"); a.href = r.url; a.download = r.name; document.body.appendChild(a); a.click(); a.remove();
    loadExports();
  } catch (e) {
    if (mix === "current" && /no audio yet/.test(e.raw || "")) { if (await ask(t("Generate the missing lines first?"), t("{err}. They are generated in the background, then the chapter is exported.", {err: e.message}), t("Generate and Export"))) bookGenerate(); }
    else if (e.status === 409 && e.body && e.body.report && abPj()) openLicence({detail: e.body.detail, report: e.body.report});  // a track that may not be used: the sheet says which, as a project's export does
    else toast(t("Export failed: {err}", {err: e.message}), 5000);
  }
  ch.exporting = false; renderBookHead();
}
let openingSelection = null, waitingForProduction = null;
let PICK = null;  // the chapters sheet: {book, chapters (read ones), last ticked index}
const bookProposalChanged = () => toast(t("The project or proposed edit changed. Review a new plan before applying the edit."), 4000);
const queueChanged = () => toast(t("The chapter list changed. Review the queue again."), 4000);
async function bookProduction() {
  const ch = BOOKCH;
  let recipes;
  try { recipes = await api("/api/books/workflows"); } catch (e) { return toast(e.message, 4000); }
  if (!recipes.length || !ch || BOOKCH !== ch) return;
  return bookRemaining(null, recipes);
}
const backingLayers = () => [...$("pk-layers").querySelectorAll("input:checked")].map(x => x.value);
function chooseRecipe(previous) {
  const recipe = PICK.recipes.find(r => r.id === $("pk-recipe").value);
  const labels = {music: t("Music"), ambience: t("Ambience"), effects: t("Sound effects")};
  $("pk-title").textContent = recipe.title[LANG];
  $("pk-layers").innerHTML = recipe.layers.map(k => `<label><input type="checkbox" value="${k}" ${!previous || previous.layers.includes(k) ? "checked" : ""}>${labels[k]}</label>`).join("");
  const note = recipe.steps.includes("generate")
    ? t("Preview saves new narration for up to {n} opening lines in the open chapter. Existing recordings stay in place.", {n: recipe.preview_lines})
    : t("This workflow uses existing recordings. Preview leaves the mix unchanged.");
  $("pk-note").textContent = note + " " + (recipe.steps.includes("export")
    ? t("Produce adds editable tracks and exports the mix.") : t("Produce adds editable tracks."));
  $("pk-listen").replaceChildren();
  pickChanged();
}
function productionOptions(recipes) {
  $("pk-production").hidden = $("pk-preview").hidden = !recipes;
  $("pk-title").nextElementSibling.hidden = !!recipes;
  $("pk-title").textContent = t("Generate Chapters");
  $("pk-listen").replaceChildren();
  if (!recipes) return;
  const job = BJOB?.book === PICK.book && BJOB.workflow && BJOB.chapters.includes(BOOKCH.chapter.n) ? BJOB : null;
  const prev = job?.workflow;
  $("pk-recipe-label").hidden = recipes.length === 1;
  $("pk-recipe").replaceChildren(...recipes.map(r => new Option(r.title[LANG], r.id, false, r.id === prev?.id)));
  $("pk-brief").value = prev?.brief || "";
  chooseRecipe(prev);
  const report = job?.reports?.find(r => r.chapter === BOOKCH.chapter.n);
  if (report?.error) { $("pk-listen").textContent = ts(report.error); return; }
  if (report) {
    const note = document.createElement("p");
    note.className = "small";
    note.textContent = t("New clips {n} · Passages {k}", {n: report.added, k: report.passages})
      + (report.fallback ? t(" · Some cues could not be confirmed. Check the mix.") : "")
      + (report.skipped ? t(" · Skipped {n} lines", {n: report.skipped}) : "");
    $("pk-listen").append(note);
    for (const clip of report.audio || []) {
      const label = document.createElement("label"), name = document.createElement("span"), audio = document.createElement("audio");
      name.textContent = clip.label; audio.controls = true; audio.preload = "metadata"; audio.src = clip.url;
      audio.onplay = () => { for (const player of $("pk-listen").querySelectorAll("audio")) if (player !== audio) player.pause(); };
      label.append(name, audio); $("pk-listen").append(label);
    }
  }
}
$("pk-recipe").onchange = () => chooseRecipe(null);
$("pk-layers").onchange = pickChanged;
$("pksheet").addEventListener("close", () => $("pk-listen").replaceChildren());
async function bookRemaining(plan = null, recipes = null) {  // Suggested chapters only prefill the manual chooser.
  const ch = BOOKCH, bid = ch.book.id;
  let b = BOOK;
  if (plan && b?.id !== bid) return queueChanged();
  if (!plan) {
    try { b = await api("/api/books/" + bid); } catch (e) { return toast(e.message, 4000); }
  }
  if (BOOKCH !== ch || abBook() !== ch || !abChapterShown() || document.querySelector("dialog[open]")) return;
  // A scoped proposal cannot silently broaden to completed or excluded chapters.
  const chs = b.chapters.filter(c => c.include && (!plan || plan.chapters.includes(c.n)));
  if (plan) {
    if (chs.length !== plan.chapters.length || chs.some(c => c.progress.state === "done") || !await plan.check()) return queueChanged();
    if (BOOKCH !== ch || abBook() !== ch || !abChapterShown() || document.querySelector("dialog[open]")) return;
  }
  PICK = {book: bid, chapters: chs, last: null, plan, recipes};
  let restore = [ch.chapter.n];
  if (recipes && BJOB?.workflow && BJOB.book === bid) {
    if (BJOB.workflow.preview && openingSelection?.book === bid && openingSelection.chapter === ch.chapter.n) restore = openingSelection.chapters;
    else if (["paused", "failed"].includes(BJOB.state) && BJOB.chapters.includes(ch.chapter.n)) {
      restore = BJOB.chapters.filter(n => !BJOB.reports?.some(r => r.chapter === n && !r.error));
    }
  }
  const status = c => { const p = c.progress || {}; return p.state === "partial" && p.lines ? t("{pct}% made", {pct: Math.round(100 * p.done / p.lines)}) : stLabel()[p.state || "new"]; };
  $("pk-list").innerHTML = (chs.map((c, k) => `<label class="bkrow pkrow"><input type="checkbox" data-k="${k}"${(recipes ? restore.includes(c.n) : c.progress.state !== "done") ? " checked" : ""}>${chStatus(c)}<span class="t" title="${esc(c.title)}">${esc(c.title)}</span><span class="small">${esc(status(c))}</span></label>`).join(""));
  productionOptions(recipes); pickChanged(); openSheet("pksheet");
  $("pk-list").querySelector("input:checked")?.closest("label").scrollIntoView({block: "nearest"});
}
const pickBoxes = () => [...$("pk-list").querySelectorAll("input")];
const picked = () => pickBoxes().filter(x => x.checked).map(x => PICK.chapters[+x.dataset.k].n);
let PICK_T = null;
function pickChanged() {
  const n = picked().length;
  $("pk-count").textContent = t("{k} of {n} chosen", {k: n, n: PICK.chapters.length});
  $("pk-go").textContent = tn(n, "Generate 1 Chapter", "Generate {n} Chapters"); $("pk-go").disabled = !n;
  if (PICK.recipes) {
    $("pk-go").textContent = t("Produce");
    $("pk-go").disabled = !n || !backingLayers().length;
    $("pk-preview").disabled = $("pk-go").disabled || !picked().includes(BOOKCH?.chapter.n);
  }
  clearTimeout(PICK_T); $("pk-est").textContent = n ? t("Estimating…") : "";
  if (PICK.recipes) { $("pk-est").textContent = ""; return; }
  if (n) PICK_T = setTimeout(async () => {  // how long, for the chapters ticked now
    const want = picked().join(","); let est;
    try { est = await api(`/api/books/${PICK.book}/estimate?chapters=${want}`); } catch (e) { $("pk-est").textContent = e.message; return; }
    if (picked().join(",") !== want) return;  // ticked again meanwhile
    $("pk-est").textContent = t("About {n} lines, {audio} of audio. It should take about {total}: splitting {split} and directing {direct} (the LLM), speech {speech}", {n: est.lines.toLocaleString(), audio: hours(est.audio_s), total: hours(est.total_s), split: hours(est.split_s), direct: hours(est.direct_s || 0), speech: hours(est.generate_s)})
      + (est.measured ? "" : t(" — a rough guess until a chapter has run here")) + t(". A chapter that is done is only exported again.");
  }, 250);
}
$("pk-list").addEventListener("click", e => {  // shift-click ticks (or unticks) every chapter between the last one and this one
  const x = e.target.closest("input"); if (!x) return;
  const k = +x.dataset.k;
  if (e.shiftKey && PICK.last != null) pickBoxes().slice(Math.min(k, PICK.last), Math.max(k, PICK.last) + 1).forEach(b => { b.checked = x.checked; });
  PICK.last = k; pickChanged();
});
$("pk-all").onclick = () => { pickBoxes().forEach(b => { b.checked = true; }); pickChanged(); };
$("pk-none").onclick = () => { pickBoxes().forEach(b => { b.checked = false; }); pickChanged(); };
$("pk-left").onclick = () => { pickBoxes().forEach(b => { b.checked = PICK.chapters[+b.dataset.k].progress.state !== "done"; }); pickChanged(); };
$("pk-cancel").onclick = () => $("pksheet").close();
$("pk-preview").onclick = () => runPicked(true);
$("pk-go").onclick = () => runPicked(false);
async function runPicked(preview) {
  const ns = picked(); if (!ns.length || !BOOKCH || BOOKCH.book.id !== PICK.book || abBook() !== BOOKCH || !abChapterShown()) return;
  if (PICK.plan) {
    const pending = PICK, ch = BOOKCH;
    $("pk-go").disabled = true;
    const valid = await pending.plan.check();
    if (PICK !== pending || !$("pksheet").open) return;
    if (!valid || BOOKCH !== ch || abBook() !== ch || !abChapterShown()) {
      $("pksheet").close(); return queueChanged();
    }
    if (picked().join(",") !== ns.join(",")) return pickChanged();
  }
  const workflow = PICK.recipes ? {id: $("pk-recipe").value, brief: $("pk-brief").value.trim(), layers: backingLayers(), preview, lang: LANG} : undefined;
  if (preview && !workflow) return;
  $("pksheet").close();
  openingSelection = preview ? {book: PICK.book, chapter: BOOKCH.chapter.n, chapters: ns} : null;
  const started = await bookRun(preview ? [BOOKCH.chapter.n] : ns, undefined, PICK.plan, workflow);
  if (started && workflow) waitingForProduction = BJOB.job;
}
function showJobChapter() { if (BJOB && BJOB.chapter) openChapter(BJOB.book, BJOB.chapter); }
let BPOLL = 0;
function pollBooksSoon(ms) {  // fast while a job runs, slower when idle (the assistant or the phone may start one), never while the page is hidden
  clearTimeout(BPOLL);
  if (!document.hidden) BPOLL = setTimeout(async () => { await pollBooks(); pollBooksSoon(); }, ms ?? (BJOB?.state === "running" ? 1500 : 5000));
}
async function pollBooks() {  // the job's progress; when it moves on, the open chapter takes the audio the server made
  let j; try { j = await api("/api/books/job"); } catch (e) { return; }
  const sig = JSON.stringify([j.job, j.state, j.book, j.chapter, j.step, j.done, j.line, j.error]), was = BJOB;
  BJOB = j;
  if (sig === BJOB_SEEN) return;
  const ended = (was?.state === "running" || j.job === waitingForProduction) && j.state !== "running";
  if (ended) waitingForProduction = null;
  BJOB_SEEN = sig;
  if (MODE === "book" && BOOKCH && (j.book === BOOKCH.book.id && j.chapter === BOOKCH.chapter.n || ended)) await refreshChapter();
  if (ended || !was || j.chapter !== was.chapter || j.chapters_done !== was.chapters_done) loadBooks(); else renderSide();
  if (j.workflow && j.state === "done" && ended && MODE === "book" && BOOKCH?.book.id === j.book && j.chapters.includes(BOOKCH.chapter.n)) {
    if (j.workflow.preview) await bookProduction();
    else if (abMixReady() && abBook() === BOOKCH) await pjLoad();
  }
  if (ended && j.state === "done" && !j.workflow?.preview) toast(j.chapters.length > 1 ? t("The chapters are done") : t("The chapter is done"));
  if (ended) loadExports();
  if (ended && j.state === "failed") toast(t("The book job stopped: {err}", {err: ts(j.error)}), 6000);
}
async function refreshChapter() {
  const ch = BOOKCH; let r;
  try { r = await api(`/api/books/${ch.book.id}/chapters/${ch.chapter.n}`); } catch (e) { return; }
  if (BOOKCH !== ch) return;
  const here = bookJobHere();
  const producing = !here && BJOB?.workflow && BJOB.book === ch.book.id && BJOB.chapters.includes(ch.chapter.n)
    && !bookWriter?.dirty() && !bookWriter?.pending;
  bookChoices(ch, r);
  if ((!LINES.book.length || producing) && r.lines.length) {  // include direction and casting from fast book jobs
    LINES.book = r.lines.map(l => ({...l, ref_id: l.ref_id ?? null, was: l.res ? l.res.path : null})); bookWriter = chapterWriter(BOOKCH, "book", bookSaved); box_reset();
  } else {
    r.lines.forEach((x, i) => {
      const l = LINES.book[i]; if (!l) return;
      if (here && x.key && !l.key && !l.res && l.text === x.text && l.voice !== x.voice) {
        resetLineClips(l);
        l.voice = x.voice;
      }
      if (here && x.text === l.text && !(l.sheet || l.words || l.delivery_id) && (x.sheet || x.words || x.delivery_id)) {  // directed by the job: taken before the page saves the line again
        for (const f of ["sheet", "dhow", "words", "sound", "delivery_id", "delivery_text", "mood", "mood2", "mix", "mstr"]) l[f] = x[f] ?? null;
        l.key = x.key || null;
      }
      if (x.key && (l.key === x.key || !l.key)) { if (x.res && !l.res) l.res = x.res; if (l.res) l.was = l.res.path; l.failed = x.failed; l.check = x.check; if (!l.key) l.key = x.key; }
    });
  }
  LINES.book.forEach((l, i) => { l.busy = here && BJOB.step === "generate" && BJOB.line === i ? true : (l.busy && l.job ? l.busy : false); });
  ch.progress = r.progress; ch.export_url = r.export_url; ch.characters = r.characters || ch.characters;
  showTitle(); render(); watchChecks(r.checking);
}
$("bh-prev").onclick = () => { const k = BOOKCH.order.indexOf(BOOKCH.chapter.n); if (k > 0) openChapter(BOOKCH.book.id, BOOKCH.order[k - 1]); };
$("bh-next").onclick = () => { const k = BOOKCH.order.indexOf(BOOKCH.chapter.n); if (k >= 0 && k < BOOKCH.order.length - 1) openChapter(BOOKCH.book.id, BOOKCH.order[k + 1]); };
$("bh-book").onclick = () => openBookSheet(BOOKCH.book.id);

// Explicit book feedback is tied to the exact saved recording. A note is independent of a vote.
function bookContext() {
  return MODE === "book" && BOOKCH ? {book_id: BOOKCH.book.id, chapter: BOOKCH.chapter.n} : {};
}
function nearbySpeech(index) {
  return {before: lines()[index - 1]?.res?.url, after: lines()[index + 1]?.res?.url};
}
// The listener may use a preceding narrative tag to check named dialogue.
// Changing the narration audio alone does not change that instruction.
function precedingNarration(index) {
  const chapter = lines(), label = chapter[index]?.label, previous = chapter[index - 1];
  if (label && label !== "NARRATOR" && label !== "OTHER" && (previous?.label || previous?.voice) === "NARRATOR") {
    return previous.text;
  }
}
function previousPerformance(index) {
  const chapter = lines(), label = chapter[index]?.label, previous = chapter[index - 1];
  if (!label || label === "OTHER" || previous?.label !== label) return;
  return JSON.stringify([previous.key, previous.res?.path, previous.voice, previous.words, previous.mood]);
}
function pauseForReview() {
  stopPlayAll();
  PLAYER.pause();
}
function inspectorLine(ch, index, line) {
  return {
    chapter: abUrl(ch, "/review"), book: ch === BOOKCH, index, count: lines().length,
    feedbackOff: ch.take_choices === null,
    notes: ch === BOOKCH && !!(line.label || line.voice) && (line.label || line.voice) !== "OTHER",
    // A just-generated take can receive its key from autosave after the last paint.
    get key() { return line.key ?? null; },
    path: line.res?.path ?? null, url: line.res?.url, color: color(line.voice),
    role: voiceNameFor(line.label) || voiceName(line.voice) || t("no voice"), voice: voiceName(line.voice) || t("no voice"),
    text: line.text, neighbors: nearbySpeech(index),
    busy: !!(line.busy || line.directing || (ch === BOOKCH && bookJobHere())),
    playing: !PLAYER.paused, pause: pauseForReview, generate: () => gen(index, false),
    adjacent: delta => { select(index + delta, false); followRow(SEL[MODE]); },
    advice: reviewAdvice, decision: (choice, pronunciation) => listenDecision(index, choice, pronunciation)
  };
}
let reviewRequest = 0;
function reviewTargets(ch) {
  const targets = studioUI.views.narrationTargets(abUrl(ch, "/review"));
  return targets ? {narration_targets: targets} : {};
}
async function listenDecision(index, choice, pronunciation, fromReviewAction = false) {
  const ch = abBook(), line = lines()[index], saved = line?.res, path = saved?.path;
  if (!ch || !line || (!path && choice !== "notes") || (ch !== BOOKCH && choice !== "review")) return;
  const request = ++reviewRequest;
  const independent = fromReviewAction && (choice === "compare" || choice === "review");
  const current = () => request === reviewRequest && (independent || document.body.classList.contains("insp")) && abChapterShown() && ch === abBook() && SEL[MODE] === index &&
    !abClipSel() && lines()[index] === line && line.res === saved && line.res?.path === path && !line.busy;
  if (!(await flushChapter(ch)) || !current()) return;
  const key = line.key;
  const submit = (choice, extra = {}) => api(abUrl(ch, "/listen"), {index, key, path, choice, ...extra});
  try {
    if (choice === "notes") {
      const url = abUrl(ch, "/memory"), speaker = line.label || line.voice;
      const data = await api(url);
      if (!current() || (line.label || line.voice) !== speaker || !Object.prototype.hasOwnProperty.call(data.cast, speaker) || document.querySelector("dialog[open]")) return;
      pauseForReview();
      return studioUI.views.memory({
        data, speaker, pronunciation, book: ch.book.title,
        save: async edit => {
          const res = await fetch(url, {method: "PUT", headers: {"Content-Type": "application/json"}, body: JSON.stringify({...edit, revision: data.revision})});
          if (!res.ok) throw srvError((await res.json().catch(() => ({}))).detail, res.statusText);
          toast(t("Direction notes updated"));
        }
      });
    }
    if (choice === "compare") {
      const data = await submit(choice);
      if (!current() || key !== line.key) return;
      pauseForReview();
      return studioUI.views.comparison({
        data, text: line.text, number: index + 1,
        save: (ticket, rating, note) => submit("save_pair", {ticket, rating, note}),
        withdraw: ticket => submit("withdraw_pair", {ticket})
      });
    }
    if (choice === "review") {
      toast(t("Listening on this Mac…"));
      const label = line.label, narration = precedingNarration(index), previous = previousPerformance(index);
      const result = await submit("review", {...reviewTargets(ch), ...(independent ? {with_emotion: true} : {})});
      if (current() && key === line.key && label === line.label && narration === precedingNarration(index) &&
          previous === previousPerformance(index) && !document.querySelector("dialog[open]")) {
        pauseForReview();
        showTakeReview(ch, index, line, result);
      }
      return;
    }
    if (ch.take_choices === null) return toast(t("Feedback recording is off or unavailable"));
    const offer = ch.take_choices?.[line.id];
    const heard = displayedTakes.has(saved) ? displayedTakes.get(saved) : saved.audio_sha256;
    if (!offer?.ticket || !heard || offer.take !== heard) return toast(t("The recording changed. Listen to the current take first."));
    const result = await submit(choice, {ticket: offer.ticket});
    if (result.logged && ch.take_choices?.[line.id] === offer) ch.take_choices[line.id] = result.offer;
    return toast(result.logged ? t("Listening choice saved locally") : t("Feedback recording is off or unavailable"));
  } catch (e) { toast(e.message); }
}

function chapterReviewSource() {
  const ch = abBook();
  if (!ch || !abChapterShown()) return;
  const rows = lines().map((line, index) => ({
    id: line.id ?? null, key: line.key ?? null, path: line.res?.path ?? null,
    text: line.text, role: voiceNameFor(line.label) || voiceName(line.voice), roleId: line.label || line.voice, url: line.res?.url,
    narration: precedingNarration(index), previousTake: previousPerformance(index),
    cast: JSON.stringify([line.voice, line.ref_id, line.support_ref_id, line.res?.ref_id, line.res?.more_refs?.map(r => r.id), line.words, line.mood])
  }));
  return {
    title: ch.chapter.title, book: ch.book.title, url: abUrl(ch, "/review"), lines: rows, advice: reviewAdvice,
    references: JSON.stringify([INFO?.bank?.current, lines().map(l => [l.label, l.voice, l.res?.ref_id])]),
    select(index, inspect = true) {
      const l = lines()[index], r = rows[index];
      if (ch !== abBook() || !abChapterShown() || !l || !r || (l.id ?? null) !== r.id || (l.key ?? null) !== r.key ||
          (l.res?.path ?? null) !== r.path || l.text !== r.text || (l.label || l.voice) !== r.roleId ||
          precedingNarration(index) !== r.narration || previousPerformance(index) !== r.previousTake) {
        return toast(t("The recording changed. Listen to the current take first."));
      }
      if (!document.body.classList.contains("insp")) toggleInspector();
      select(index, inspect);
      $("review-line-tab")?.click();
      if (inspect && l.res && !l.busy) listenDecision(index, "review");
    }
  };
}

async function reviewChapter(inline = false) {
  const ch = abBook();
  if (!ch || !(await flushChapter(ch)) || ch !== abBook() || !abChapterShown()) return;
  if ((MODE === "book" && bookJobHere()) || lines().some(l => l.busy || l.pending)) {
    toast(t("Wait for the book job to finish before reviewing this chapter."));
    return;
  }
  stopPlayAll();
  const source = chapterReviewSource();
  if (inline) return source;
  studioUI.views.reviewChapter(source);
}

function reviewAdvice(code, voice) {
  const advice = {
    silent: t("No audible signal"), nonfinite: t("Invalid audio samples"), saturation: t("Check for distortion"),
    words: t("Compare the words below"), voice: t("Compare the speaker with the reference"),
    contraction: t("Listen for a contracted or expanded word."),
    homophone: t("The characters may sound alike. Confirm the wording in context."),
    readings_differ: t("The second listener heard the script. Check this word by ear."),
    script_laughter: t("The narration mentions laughter. Check whether the opening sound is a laugh."),
    cast: t("Check for a voice switch. This take is closer to {name}.", {name: voice || ""}),
    reference_audio: t("The take may be reading the voice reference"),
    repeated_line: t("The whole line may have been read twice"),
    click: t("Listen for a click or a hard cut"),
    hidden_clipping: t("Listen for distortion from flattened peaks"),
    voiced_whisper: t("A requested whisper may sound voiced here"),
    script_whisper: t("The preceding narration describes a whisper. Listen for ordinary speech here."),
    role_voice: t("This character used a different voice earlier. Check the assignment."),
    level_jump: t("Listen for a level change within the same performance."),
    ambiguous_cast: t("This take does not clearly match the assigned voice. Check it against the cast."),
    slower_than_cue: t("The narration calls for speed. This line is slower than the voice reference."),
    faster_than_cue: t("The narration calls for a slow line. This reading is faster than the voice reference."),
    slow: t("This reading may be slower than the target"),
    pause: t("Check the long pause"), rushed: t("Check the pace"), delivery: t("Compare the delivery with the direction")
  };
  return advice[code] || code;
}

function reviewedTake(url, result) {
  const status = {
    pass: t("No issues detected in completed checks"), check: t("Listen again"),
    retry: t("Try a fresh take"), partial: t("Partial review")
  };
  const scores = Object.entries(result.scores || {}).sort((a,b) => b[1]-a[1]);
  const details = [];
  if (result.spelling_only) details.push(t("Spelling differs but the expected sounds match"));
  if (result.confirmation) details.push(t("Second reading") + " · " + result.confirmation.model + " · " + result.confirmation.heard);
  if (scores.length) details.push(t("Mood estimate") + " · " + ml(scores[0][0]) + " " + Math.round(100 * scores[0][1]) + "%");
  if (result.similarity != null) details.push(t("Voice similarity") + " · " + result.similarity.toFixed(2));
  if (result.cast_size) details.push(t("Other chapter voices compared") + " · " + result.cast_size);
  details.push(t("Local checks") + " · " + [t("Audio"), ...new Set(Object.values(result.models))].join(" · "));
  const issues = result.issues.map(x => {
    const at = Number.isFinite(x.at_s) ? x.at_s : null;
    return {code: x.code, advice: reviewAdvice(x.code, result.closer_voice), at, label: at == null ? "" : t("Listen at") + " " + secs(at)};
  });
  const missing = new Set(Object.keys(result.missing));
  if (!result.checked.includes("speaker")) missing.add("embed_speaker/1");
  if (!result.checked.includes("transcript")) missing.add("transcribe/1");
  return {url, status: status[result.status === "pass" && missing.size ? "partial" : result.status],
    heard: result.heard ?? t("Transcription unavailable"), issues, details, missing: [...missing],
    similarity: Number.isFinite(result.similarity) ? result.similarity : undefined,
    pace: result.review?.evidence?.pace,
    manuscriptCue: result.manuscript_cue,
    targetMood: result.direction_target?.kind === "emotion" ? ml(result.direction_target.target) : undefined,
    castEvidence: result.cast_evidence, relativePace: result.relative_pace, continuity: result.continuity,
    repair: result.repair, deferred: !!result.emotion_deferred};
}

function showTakeReview(ch, index, line, result) {
  // A modal keeps the page's editor idle until the server has selected or restored a take.
  const saved = line.res, url = abUrl(ch, "/listen"), report = abUrl(ch, "/review");
  const own = ch === OWNCH, writer = own ? ownWriter : bookWriter;
  const original = {key: line.key ?? null, path: saved.path};
  let current = original, preview;
  const capture = raw => {
    const row = studioUI.views.reviewed(report, index, original.key, original.path, raw);
    // The user can change or clear the chapter's minimum while local checks run.
    if (raw.repair?.action === "pace" && raw.repair.factor > 1 && studioUI.views.narrationTargets(report)?.[raw.repair.unit] !== raw.repair.goal) {
      raw = {...raw, repair: undefined};
    }
    const paced = row?.issues?.some(i => i.code === "slow");
    return reviewedTake(saved.url, paced ? {...raw, issues: row.issues, status: raw.status === "pass" ? "check" : raw.status} : raw);
  };
  const send = async (choice, extra) => {
    if (ch !== abBook() || line !== lines()[index] || line.res !== saved || line.busy || (!own && bookJobHere()) || writer.dirty() || writer.pending) {
      throw new Error(t("The recording changed. Listen to the current take first."));
    }
    return api(url, {index, choice, ...current, ...extra});
  };
  studioUI.views.review({
    number: index + 1, text: line.text, role: voiceNameFor(line.label) || voiceName(line.voice), neighbors: nearbySpeech(index),
    original: capture(result), estimate: async () => capture(await send("review", {with_emotion: true, ...reviewTargets(ch)})),
    resolve: keep => {
      // An interrupted save or undo may still have reached the server. Publish a
      // candidate only after the reloaded chapter confirms this exact take.
      const opened = abBook(), retained = lines()[index];
      if (!opened || abUrl(opened, "/review") !== report || retained?.id !== line.id ||
          retained?.res?.path !== current.path || (retained.key ?? null) !== current.key) return;
      studioUI.views.resolved(report, index, original.key, original.path, keep);
      if (!keep && preview) studioUI.views.reviewed(report, index, current.key, current.path, preview);
    },
    preview: async (ticket, supportId) => {
      const answer = await send("preview_repair", {ticket, support_ref_id: supportId});
      preview = answer.review;
      return {candidate: reviewedTake(answer.url, answer.review), ticket: answer.ticket, nextPreview: answer.next_preview};
    },
    select: async ticket => {
      const answer = await send("select_repair", {ticket});
      current = {key: answer.key, path: answer.path};
      return answer.ticket;
    },
    refresh: async () => {
      if (ch !== abBook()) return true;
      if (writer.dirty() || writer.pending) return false;
      if (own) {
        if (!(await ownLoad(ch.chapter.n))) return false;
        setMode("own");
      } else await openChapter(ch.book.id, ch.chapter.n);
      const opened = abBook();
      if (opened === ch) return false;
      if (opened?.book.id === ch.book.id && opened.chapter.n === ch.chapter.n && lines()[index]?.id === line.id) select(index);
      return true;
    },
    leave: own ? undefined : () => {
      if (BOOKCH !== ch) return true;
      if (bookWriter.dirty() || bookWriter.pending) return false;
      forgetBookChapter();
      setMode(LINES.sample.length ? "sample" : "own");
      return true;
    }
  });
}
