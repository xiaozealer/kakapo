// Electron gets a fresh origin each launch. Mirror only Studio preferences
// explicitly set by pref(), plus the narrator dialog's skip choice. Keep the
// original browser and Swift storage scoped to their original origins.
let desktopState, desktopTimer, desktopPending, desktopLast, desktopSending;
const desktopWrites = new Set();
// Vue reads preferences when controls mount. Seed the new origin first.
let desktopLoadError;
async function desktopPrepare() {
  window.kakapoDesktop.onBeforeClose(desktopClose);
  try {
    const state = await api("/api/desktop/state");
    for (const [key, value] of Object.entries(state.preferences)) localStorage.setItem("studio." + key, value);
    desktopState = state;
    desktopLast = JSON.stringify(state);
  } catch (error) { desktopLoadError = error; }
}
function desktopRestore() {
  if (desktopLoadError) throw desktopLoadError;
  document.addEventListener("close", () => {
    if (pref("narratorskip")) desktopPreference("narratorskip", "1");
  }, true);
  const lang = pref("lang");
  if (lang && Object.hasOwn(I18N.languages, lang) && LANG !== lang) { LANG = lang; relang(); }
  setPanes(!narrow() && pref("side") !== "0", innerWidth > 1100 && (pref("insp") ? pref("insp") === "1" : innerWidth >= 1280));
  $("draft-recover").hidden = !Object.keys(desktopState.drafts).length;
  if (!$("draft-recover").hidden) toast(t("Unsaved drafts found. Open Projects → New → Recover Drafts."), 10000);
}
function desktopPreference(key, value) {
  if (!desktopState || desktopState.preferences[key] === value) return;
  desktopState.preferences[key] = value;
  desktopChanged();
}
function desktopChanged() {
  if (!desktopState || desktopTimer) return;
  desktopTimer = setTimeout(() => {
    desktopTimer = null;
    desktopFlush().catch(() => toast(t("Could not save desktop preferences or recovery drafts."), 5000));
  }, 120);
}
// Previously interrupted sessions' drafts are never reused or automatically
// applied. Each live writer gets a new identity. Its copy vanishes only once
// the matching normal chapter or clip save has been acknowledged.
const draftIds = new WeakMap();
function desktopDrafts() {
  const drafts = {};
  function keep(writer, draft) {
    if (!draftIds.has(writer)) draftIds.set(writer, crypto.randomUUID());
    drafts[draftIds.get(writer)] = chapterDraft(draft);
  }
  if (OWNCH ? ownWriter?.dirty() : ($("src").value || LINES.own.length)) {
    keep(ownWriter || $("src"), {text: $("src").value, lines: LINES.own});
  }
  if (BOOKCH && bookWriter?.dirty()) keep(bookWriter, {lines: LINES.book});
  for (const edit of PJ_TEXT.values()) keep(edit, {text: edit.text, lines: []});
  return drafts;
}
function desktopFlush() {
  // Retry the exact unacknowledged snapshot before sending newer edits. The
  // server accepts an identical retry even if its first reply was lost.
  async function write() {
    while (true) {
      if (!desktopSending) {
        const snapshot = {...desktopState, drafts: {...desktopState.drafts, ...desktopDrafts()}};
        const body = JSON.stringify(snapshot);
        if (body === desktopLast) return;
        desktopSending = JSON.parse(body);
      }
      const {revision} = await api("/api/desktop/state", desktopSending);
      desktopState.revision = desktopSending.revision = revision;
      desktopLast = JSON.stringify(desktopSending);
      desktopSending = null;
    }
  }
  if (!desktopPending) desktopPending = write().finally(() => { desktopPending = null; });
  return desktopPending;
}
function desktopBusy() {
  return !!(BUSY || REC || DS_JOB || BUILD_WATCH || plugBusy() || BJOB?.state === "running" || PJ.busy || PJ.speaking ||
    PJ.job && !PJ_DONE.includes(PJ.job.st?.state) || Object.values(LINES).some(list => list.some(l => l.busy || l.pending)));
}
function desktopUpdateBlocked() {
  return desktopBusy() || !!(desktopLoadError || PJ.drag || edIsOpen() || document.querySelector("dialog[open]:not(#setupsheet)") ||
    (!OWNCH && ($("src").value.trim() || LINES.own.length)) || (!BOOKCH && bookWriter?.dirty()));
}
async function desktopClose() {
  if (!desktopState) return true; // startup failed before editing became available
  if (desktopBusy() && !window.confirm(t("Work is in progress. Stop it and close Kakapo?"))) return false;
  return desktopSave();
}
async function desktopSave() {
  try {
    document.activeElement?.blur(); // commit a focused name field
    clearTimeout(saveOwn.t);
    clearTimeout(BSAVE_T);
    clearTimeout(PJ.textT);
    if (OWNCH) pref("ownsel", `${OWNCH.chapter.n}:${SEL.own}`);
    const results = await Promise.all([
      !OWNCH || flushChapter(OWNCH), !BOOKCH || flushChapter(BOOKCH),
      ...Array.from(PJ_TEXT.values(), edit => pjTextSave(edit)), ...desktopWrites,
    ]);
    if (desktopState) await desktopFlush();
    if (results.every(result => result !== false) && !PJ_TEXT.size && !desktopWrites.size &&
        !(OWNCH && ownWriter.dirty()) && !(BOOKCH && bookWriter.dirty())) return true;
  } catch { /* keep the editor and exportable in-memory drafts */ }
  desktopShowDrafts(true);
  return false;
}
function desktopShowDrafts(failed = false) {
  const entries = failed ? desktopDrafts() : desktopState.drafts;
  const list = $("draft-list");
  $("draft-retry").hidden = !failed;
  $("draft-status").textContent = failed ? t("Could not save. Try again before closing.") :
    t("Recover text and speaker names into a new chapter. Your existing work stays in place.");
  list.replaceChildren();
  for (const [key, draft] of Object.entries(entries)) {
    const row = document.createElement("div");
    row.className = "gr";
    const preview = document.createElement("span");
    preview.className = "glabel";
    preview.textContent = draftPreview(draft);
    row.append(preview);
    const button = (label, action) => {
      const b = document.createElement("button");
      b.className = "btn"; b.textContent = label; b.onclick = action;
      row.append(b);
    };
    button(t("Export"), () => exportDraft(draft));
    if (!failed && OWNS) button(t("Import"), async () => {
      $("draft-sheet").close();
      if (await importDraft(draft)) {
        delete desktopState.drafts[key];
        $("draft-recover").hidden = !Object.keys(desktopState.drafts).length;
        desktopChanged();
      }
    });
    list.append(row);
  }
  openSheet("draft-sheet");
}
$("draft-recover").onclick = () => { newShut(); desktopShowDrafts(); };
$("draft-done").onclick = () => $("draft-sheet").close();
$("draft-retry").onclick = async () => {
  $("draft-retry").disabled = true;
  try { if (await desktopSave()) $("draft-sheet").close(); }
  finally { $("draft-retry").disabled = false; }
};
