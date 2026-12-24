// Both views and the model picker must offer the same actions while setup is polling.
/**
 * @param {import("../../../../frontend/src/features/models/catalog").Plugin} plugin
 * @param {{state: string, stage?: string, frac?: number, progress?: import("../../../../frontend/src/features/models/setupProgress").SetupProgress} | undefined} job
 * @param {string} [currentSpeech]
 */
function modelStatus(plugin, job, currentSpeech) {
  const state = plugin.state || {}, variant = plugin.variant;
  const added = plugin.source === "installed";
  const model = !!plugin.runtime || (!added && !!variant && variant.download_mb > 0);
  const installed = !!state.installed, active = !!plugin.chat?.in_use || (!!state.ready && !!plugin.speech && plugin.speech === currentSpeech);
  const running = job?.state === "running";
  const local = state.runs_here && (!state.remote || state.remote.set_up) && (!state.local_server || state.local_server.set_up);
  const setup = local && (state.environment?.ready || state.environment?.makes);
  const fetches = model && (state.weights || []).some(w => !w.present);
  const removable = !running && !active && !plugin.in_use && (added || (model && installed));

  function action() {
    if (running) return "stop";
    if (!local) return "";
    if (active) return "current";
    if (state.ready && plugin.speech) return "narrate";
    if (installed) return plugin.chat ? "use" : "ready";
    return setup ? "setup" : "";
  }

  // Only what the server measured: bytes on disk against a known total. A stage it cannot measure (making the
  // environment, checking files, starting the worker) has no fraction, and its bar is indeterminate.
  const p = running ? job?.progress : undefined;
  const done = p?.unit === "bytes" && typeof p.completed === "number" ? p.completed : undefined;
  const total = done !== undefined && p?.source === "measured" && typeof p.total === "number" && p.total > 0 ? p.total : 0;
  const progress = total && done !== undefined ? Math.max(0, Math.min(done / total, 1)) : undefined;
  const mb = total / 1e6, downloaded = (done ?? 0) / 1e6;
  return {model, added, installed: installed || active, running, progress, measured: done !== undefined ? p : undefined, mb, downloaded,
    action: action(), removable, fetches, showNext: !state.ready && (!model || !setup)};
}
