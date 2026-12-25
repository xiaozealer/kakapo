// The module loads after the page and its editor bindings. Start requests only
// once Vue owns the controls that will display their results.
let studioUI;
// Finder can open Studio before the Vue module and restored chapter are ready.
// Defer a launch request only at startup. Never replay a blocked request later.
let launchProject;
function deferFinderOpen(event) {
  event.stopImmediatePropagation();
  if (typeof event.detail?.project === "string") launchProject = event.detail.project;
}
window.addEventListener("studio:openProject", deferFinderOpen, true);
async function startStudio(ui) {
  studioUI = ui;
  if (globalThis.kakapoDesktop) {
    try { await desktopRestore(); }
    catch (e) {
      $("lines").innerHTML = emptyState("warn", t("Could not start"), e.message);
      return;
    }
  }
  AB.open = pref("strip") === "1";
  abRender();
  loadExports();
  loadProjects();
  init().then(() => {
    window.removeEventListener("studio:openProject", deferFinderOpen, true);
    if (launchProject) window.dispatchEvent(new CustomEvent("studio:openProject", {detail: {project: launchProject}}));
    launchProject = null;
  }).catch(e => {
    window.removeEventListener("studio:openProject", deferFinderOpen, true);
    $("lines").innerHTML = emptyState("warn", t("Could not start"), e.message);
  });
}

async function refreshAssistantInfo() {
  const previous = INFO;
  INFO = await api("/api/info");
  const switched = previous?.bank?.current !== INFO.bank?.current;
  if (switched) {
    DEFAULT_REF = {};
    await loadSample();
  } else {
    // A changed standing reference supersedes only that voice's cached choice.
    const old = new Map((previous?.voices || []).map(v => [v.name, v.default_ref]));
    for (const voice of INFO.voices) {
      if (old.get(voice.name) !== voice.default_ref) delete DEFAULT_REF[voice.name];
    }
  }
  renderCast();
  // render() also schedules an autosave for an open manuscript.
  if (switched && MODE === "sample") render();
}

// loadBooks() only refreshes imported books. A template lives in My Chapters.
async function reloadAssistantChapter(n, current) {
  const here = () => current() && !ownBusy();
  if (!here()) return false;
  const shelf = await api(`/api/books/${OWN_BOOK}`);
  if (!here() || !shelf.chapters.some(c => c.n === n)) return false;
  if (!(await ownLoad(n, here))) return false;
  OWNS = shelf.chapters; OWN_T = +shelf.updated || Date.now() / 1000;
  renderSide();
  return true;
}

async function openAssistantChapter(n, current) {
  if (!(await reloadAssistantChapter(n, current))) return false;
  OWNOPEN = true; pref("ownopen", "1");
  stopPlayAll(); PLAYER.pause();
  setMode("own"); showCompose(true);
  return true;
}
