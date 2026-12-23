// A writer belongs to one loaded chapter. A slow PUT must never publish keys for a
// different edit, or mark a later chapter as saved. Readers that need server state
// (timeline, export, generation) join the same write as the autosave timer.
const localLineFields = new Set(["busy", "pending", "job", "failed", "check", "key", "req", "directing", "editing", "was"]);
function chapterBody(mode) {
  const lines = LINES[mode].map(line => {
    const saved = {};
    for (const [key, value] of Object.entries(line)) if (!localLineFields.has(key)) saved[key] = value;
    saved.req = ttsBody(line);
    return saved;
  });
  return JSON.stringify(mode === "own" ? {lines, text: $("src").value} : {lines});
}
function chapterWriter(ch, mode, accepted) {
  let saved = chapterBody(mode), pending = null, revision = 0;
  const current = () => ch === (mode === "own" ? OWNCH : BOOKCH);
  async function write() {
    try {
      while (current()) {
        const body = chapterBody(mode);
        if (body === saved) return true;
        const response = await fetch(abUrl(ch, "/lines"), {method: "PUT", headers: {"Content-Type": "application/json"}, body});
        if (!response.ok) throw srvError((await response.json().catch(() => ({}))).detail, response.statusText);
        const result = await response.json();
        saved = body;
        revision++;
        if (!current()) return false;
        if (chapterBody(mode) !== saved) continue;  // edits made while the request was in flight
        (result.keys || []).forEach((key, i) => { if (LINES[mode][i]) LINES[mode][i].key = key; });
        // Keep the server's stable identity for a new or duplicated line across retakes.
        if (result.ids?.length === LINES[mode].length) {
          result.ids.forEach((id, i) => { LINES[mode][i].id = id; });
          saved = chapterBody(mode);
        }
        accepted(result);
        return true;
      }
    } catch (error) {
      if (current()) toast(t("Could not save the chapter: {err}", {err: error.message}), 5000);
    }
    return false;
  }
  return {
    dirty: () => chapterBody(mode) !== saved,
    flush() {
      if (!pending) pending = write().finally(() => { pending = null; });
      return pending;
    },
    get pending() { return pending; },
    get revision() { return revision; },
  };
}
async function flushChapter(ch = abBook()) {
  if (!ch) return true;
  if (ch === OWNCH) return await ownSend() && ch === OWNCH;
  if (ch !== BOOKCH) return false;
  clearTimeout(BSAVE_T);
  return await bookWriter.flush() && ch === BOOKCH;
}
