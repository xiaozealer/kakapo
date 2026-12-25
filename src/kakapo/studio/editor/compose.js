// ---- chapters
function showTitle() {
  const named = MODE === "own" && !!OWNCH, c = named ? ownChap() : null;  // a chapter of your own: its name, in place
  $("crumb").hidden = named; $("ownname").hidden = !named;
  if (named && document.activeElement !== $("ownname")) { $("ownname").value = c && c.named ? c.title : ""; $("ownname").placeholder = ownTitle(c); }
  renderSide();
  if (MODE === "book" && BOOKCH) { $("crumb").textContent = BOOKCH.chapter.title; $("subtitle").textContent = `${BOOKCH.book.title} · ${tn(LINES.book.length, "1 line", "{n} lines")}`;
    $("cnt-sample").textContent = LINES.sample.length || ""; $("cnt-own").textContent = LINES.own.length || ""; return; }
  $("crumb").textContent = MODE === "own" ? t("Your own chapter") : t("Sample chapter");
  const sm = $("subtitle").dataset;
  $("subtitle").textContent = MODE === "own" ? (LINES.own.length ? tn(LINES.own.length, "1 line", "{n} lines") : t("Paste text to begin")) : (sm.sample ? `${sm.sample} · ${tn(+sm.n, "1 line", "{n} lines")}` : "");
  $("cnt-sample").textContent = LINES.sample.length || ""; $("cnt-own").textContent = LINES.own.length || "";
}
// A restored or slow-loading chapter must yield to a newer sidebar choice,
// even when the new destination is a timeline or Exports.
let workspaceRequest = 0;
function beginNavigation(valid = () => true) {
  const request = ++workspaceRequest;
  return () => request === workspaceRequest && valid();
}
function setMode(m) {
  beginNavigation();
  exLeave(); pjLeave();
  displayChapter(m);
}
function displayChapter(m) {
  MODE = m; $("tab-sample").removeAttribute("aria-current"); $("tab-own").removeAttribute("aria-current");
  if (m !== "book") $(m === "own" ? "tab-own" : "tab-sample").setAttribute("aria-current", "page");
  $("bookhead").hidden = m !== "book"; if (m !== "book") { renderSide(); if (BOOKCH) pref("bookch", ""); }
  $("compose").hidden = m !== "own"; showCompose(!LINES.own.length || $("composebtn").getAttribute("aria-expanded") === "true");
  showTitle(); render();
  if (narrow()) setSidebar(false);
}
function showCompose(open) {
  $("composebtn").setAttribute("aria-expanded", open); $("composebody").hidden = !open;
  const src = $("src").value.trim(); $("composehint").textContent = open || !src ? "" : t("{n} characters", {n: src.length});
}
async function split() {  // true when the text was split
  if ($("split").disabled || MODE !== "own" || !abChapterShown()) return false;
  const text = $("src").value.trim(); if (!text) { toast(t("Paste some text first")); return false; }
  // The parser can finish after a chapter switch, a manual edit, or an accepted
  // retake. Compare the same draft we would save, including its source text.
  const ch = OWNCH, draft = chapterBody("own"), info = $("splitinfo");
  const here = () => MODE === "own" && ch === OWNCH && abChapterShown();
  $("split").disabled = true;
  try {
    if (!INFO.voices.length && !(await starterVoices())) return false;
    if (!here() || draft !== chapterBody("own")) return false;
    info.innerHTML = `<span class="spin"></span> ` + esc(INFO.llm ? t("Finding speakers and moods…") : t("Loading the LLM (first time ~1 min)…"));
    const r = await api("/api/parse", {text});  // splitting does not cast: voices are given by hand, or by Cast Automatically under Speakers
    if (!here()) return false;
    if (draft !== chapterBody("own")) { toast(t("The project changed.")); return false; }
    const parsed = r.lines.map(l => ({...l, ref_id: null, res: null}));
    LINES.own = parsed; SEL.own = 0;
    if (r.method !== "script") INFO.llm = r.method === "llm";
    showTitle(); render();
    const hosts = ownProfiles() ? (r.unknown || []).filter(c => c in OWNCH.cast) : [];
    const cast = hosts.length ? await recast(false, hosts) : null;  // a template's speakers: given fitting voices now, with no LLM
    if (!here() || parsed !== LINES.own || text !== $("src").value.trim()) return false;
    const unknown = (r.unknown || []).filter(c => !(cast && cast.cast && c in cast.cast));
    $("splitinfo").textContent = `${tn(r.lines.length, "1 line", "{n} lines")} · ${r.method === "llm" ? t("speakers and moods by the LLM") : r.method === "script" ? t("speakers from the script's names") : t("rule-based (LLM unavailable): check the speakers")}`
      + (unknown.length ? " · " + t("no voice of their own yet, read by the narrator: {names} · choose their voices under Speakers", {names: tj(unknown)}) : "");
    return true;
  } catch (e) {
    if (here()) toast(t("Split failed: {err}", {err: e.message}), 5000);
    return false;
  } finally {
    $("split").disabled = false;
    if (info.querySelector(".spin")) info.textContent = "";
  }
}
// ---- starter voices (casting/starter.py): a bank with no voice gets three synthetic ones, designed from descriptions by
// a speech model set up here, so a newcomer hears a line without recording anyone. INFO.starter: {ready, model, need}
const starterCan = () => !!((INFO.starter || {}).ready || (INFO.starter || {}).need);
const starterLang = () => { const x = ($("src") || {}).value || ""; return x.trim() ? (/[\u3400-\u9fff]/.test(x) ? "zh" : "en") : LANG === "zh" ? "zh" : "en"; };
async function starterVoices(check) {  // true when the bank has voices afterwards
  if (INFO.voices.length) return true;
  const s = INFO.starter || {}, title = t("This voice bank has no voices yet");
  const about = t("A voice is what the lines are spoken in.") + " ";
  if (!s.ready && !s.need) {  // no model that designs voices runs here: one's own voice
    if (await ask(title, about + t("Record yourself reading for half a minute, or add recordings you have."), t("Record a Voice…"))) openAdd("record");
    return false;
  }
  const own = ((INFO.facts || {}).presets || []).length ? "" :  // the model in use speaks only in voices of its own
    " " + t("To use your own voice instead, cancel and press Record a Voice….");
  if (!s.ready) {
    const ch = OWNCH ? OWNCH.chapter.n : null, mode = MODE;
    if (await ask(title, about + t("{name} can make three starter voices (a narrator, a woman and a man): synthetic voices, no one's recording. It is a {size} download (once), and it speaks your lines too.", {name: s.need.name, size: gb(s.need.download_mb || 0)}) + " " + t("Setting it up accepts its licence: {licence}.", {licence: s.need.licence || t("no licence stated")}) + own, t("Set Up"))) {
      if (typeof check === "function") await check();
      SETUP.queue = []; SETUP.resume = {still: () => MODE === mode && (mode !== "own" || (OWNCH && OWNCH.chapter.n === ch)), run: starterVoices};
      await openSetup(); await plugGo(s.need.id);
    }
    return false;
  }
  if (!await ask(title, about + t("{name} can make three starter voices now (a narrator, a woman and a man): synthetic voices, no one's recording. It takes about a minute.", {name: s.model}) + own, t("Make Starter Voices"))) return false;
  if (typeof check === "function") await check();
  return starterMake();
}
async function starterMake() {
  toast(t("Making the starter voices: about a minute…"), 240000);
  try {
    const r = await api("/api/voices/starter", {lang: starterLang()});
    INFO = await api("/api/info"); DEFAULT_REF = {}; renderCast(); render();
    toast(t("Starter voices made: {names}. Hear them under Cast.", {names: tj(r.voices.map(v => v.name))}), 6000);
    return INFO.voices.length > 0;
  } catch (e) { toast(t("The starter voices could not be made: {err}", {err: e.message}), 7000); return false; }
}
