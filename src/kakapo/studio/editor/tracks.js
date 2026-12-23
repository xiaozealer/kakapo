// ---- drawing: the toolbar, the reference video, the ruler, a row per track with its clips, the playhead
function pjRender() {
  if (!pjShown()) return abPj() ? abRender() : undefined;  // the chapter's own Music and Sounds tracks, in its strip
  const p = PJ.p, nm = $("pjname");
  if (document.activeElement !== nm) nm.value = p ? p.name : ((PJ.list || []).find(x => x.id === PJ.id) || {}).name || "";
  const job = pjJobHere(), sub = $("pjsub");
  sub.textContent = job ? pjJobLine(job) : PJ.busy || (p ? `${tn(pjTracks().length, "1 track", "{n} tracks")} · ${clock(pjTotal())}` : "");
  if (job) sub.insertAdjacentHTML("beforeend", ` <button class="linkbtn" onclick="pjShowJob()">${t("Show")}</button>`);
  const has = Object.keys(pjClips()).length > 0;
  $("pjplay").disabled = $("pjexport").disabled = !has;
  $("pjmore").disabled = !p;
  $("pjaddbtn").hidden = !PJ.intents; $("pjaddbtn").disabled = !p; $("pjzout").disabled = PJ.zoom <= 1 || !has; $("pjzin").disabled = !has;
  $("pjinspbtn").setAttribute("aria-pressed", document.body.classList.contains("insp"));
  pjRef(); pjTimeline(); pjShowPlay(true); pjClipBar();
}
function pjRefreshTimeline() { if (pjShown()) pjTimeline(); else if (abPj()) abRender(); }
function pjTimeline() {
  const box = $("pjtl"), p = PJ.p;
  if (PJ.drag || !pjShown()) return;
  if (box.contains(document.activeElement) && document.activeElement.matches(".pj-tname")) return;  // a track's name being typed
  studioUI.views.timeline(box, false);
  if (p) pjHead();
}
function pjScale(box, base, zoom) { return Math.max(240, box.clientWidth - PJ_HEAD - 2) / base * zoom; }  // pixels a second: `base` seconds fill the box at zoom 1
function pjHeadAt(box, head, knob, x, follow) {  // the playhead and the ruler's knob x pixels in; following, the box scrolls to keep it in view
  const h = $(head), kn = $(knob);
  if (h) h.style.left = PJ_HEAD + x + "px";
  if (kn) kn.style.left = x + "px";
  if (follow && (x < box.scrollLeft || PJ_HEAD + x > box.scrollLeft + box.clientWidth - 24)) box.scrollLeft = Math.max(0, x - 24);
}
function pjZoomOf(box, st, zoom, render) {  // st: PJ or AB ({t, pps, zoom}); the playhead stays where it is on the screen
  const keep = st.t * st.pps - box.scrollLeft;
  st.zoom = Math.max(1, Math.min(64, zoom)); render();
  box.scrollLeft = Math.max(0, st.t * st.pps - keep);
}
function pjDropZone(zone, ok, drop) {  // files dragged over a timeline mark it; dropped: drop(files, the row, the pixels into its lane)
  ["dragenter", "dragover"].forEach(k => zone.addEventListener(k, e => { if (ok() && e.dataTransfer?.types?.includes("Files")) { e.preventDefault(); zone.classList.add("drop"); } }));
  zone.addEventListener("dragleave", e => { if (!e.relatedTarget || !zone.contains(e.relatedTarget)) zone.classList.remove("drop"); });
  zone.addEventListener("drop", e => {
    zone.classList.remove("drop");
    if (!e.dataTransfer?.files?.length || !ok()) return;
    e.preventDefault();
    const row = e.target.closest?.(".pj-row"), lane = e.target.closest?.(".pj-lane");
    drop(e.dataTransfer.files, row, lane ? (e.clientX - lane.getBoundingClientRect().left) : undefined);
  });
}
function pjOnResize(el, fn) { if (window.ResizeObserver) { let raf = 0; new ResizeObserver(() => { cancelAnimationFrame(raf); raf = requestAnimationFrame(fn); }).observe(el, {box: "border-box"}); } }
const pjOver = c => +((c.checks && c.checks.overrun_s) || 0);  // how much longer the take is than the time it should fit
function pjClipState(c) {  // one sentence on a clip that is not simply ok: waiting for its take, failed, or too long
  if (c.status === "failed") return c.error ? ts(c.error) : t("Making this clip failed.");
  if (c.status === "pending") return t("Not made yet: select it and press Generate.");
  if (c.status === "stale") return t("Its take was made from an earlier version: make it again.");
  if (pjOver(c) > 0.05) return t("The take runs {s} longer than the time it should fit.", {s: secs(pjOver(c))});
  return "";
}
const pjHeard = c => { const tr = c.checks && c.checks.transcript; return tr && (!tr.take || tr.take === pjTake(c)) ? tr : null; };  // a transcript of the take in use
function pjPeaks(key) {
  return PJ_PEAKS[key] ||= pjApi("GET", artUrl(key, "/peaks?n=800")).then(r => { PJ_PEAKS_V[key] = r; return r; }).catch(() => null);
}
function pjArt(key) {
  return PJ_ART[key] ||= pjApi("GET", artUrl(key)).then(r => { PJ_ART_V[key] = r; return r; }).catch(() => { PJ_ART_V[key] = {failed: true}; return null; });
}
async function pjDraw(cv) {  // the waveform of the part of the take that is heard: [min, max] per column, around the middle
  const key = cv.dataset.key; if (!key) return;
  const r = await pjPeaks(key); if (!r || !r.peaks || !r.peaks.length || !cv.isConnected) return;
  const w = cv.clientWidth, h = cv.clientHeight, dpr = devicePixelRatio || 1; if (!w || !h) return;
  cv.width = w * dpr; cv.height = h * dpr;
  const g = cv.getContext("2d"); g.scale(dpr, dpr);
  const P = r.peaks, dur = +r.dur || 1, from = +cv.dataset.from || 0, len = +cv.dataset.len || dur, mid = h / 2;
  g.fillStyle = getComputedStyle(cv.parentElement).getPropertyValue("--k").trim() || "#0071e3"; g.globalAlpha = .7;
  for (let x = 0; x < w; x += 2) {
    const a = Math.floor((from + x / w * len) / dur * P.length), b = Math.max(a + 1, Math.floor((from + (x + 2) / w * len) / dur * P.length));
    let lo = 0, hi = 0;
    for (let i = Math.max(0, a); i < b && i < P.length; i++) { lo = Math.min(lo, +P[i][0]); hi = Math.max(hi, +P[i][1]); }
    const y0 = mid - Math.max(.5, Math.min(1, hi) * mid), y1 = mid - Math.min(-.5, Math.max(-1, lo) * mid);
    g.fillRect(x, y0, 1.4, y1 - y0);
  }
}
function pjMarkSel() {
  if (PJ.listen && PJ.sel !== PJ.listen) pjPause();
  pjClipBar();
  window.dispatchEvent(new Event("studio:selection"));
  document.querySelectorAll("#pjtl .pj-clip, #abbody .pj-clip[data-cid]").forEach(el => { const on = el.dataset.cid === PJ.sel || PJ.extraClips?.includes(el.dataset.cid); el.classList.toggle("on", on); el.setAttribute("aria-pressed", on); });
}
function pjShowInsp() {  // a clip clicked opens the inspector, where what can be done with it is: not on a phone, nor once it was closed by hand
  if (INSP_SHUT || narrow() || document.body.classList.contains("insp")) return;
  setPanes(!document.body.classList.contains("noside"), true);
}
function pjSelect(cid) { if (PJ.sel === cid && !PJ.extraClips?.length) return; PJ.extraClips = []; PJ.sel = cid; pjMarkSel(); renderInspector(); }
const pjZoom = f => pjZoomOf($("pjtl"), PJ, PJ.zoom * f, pjRender);
// ---- the reference video: shown above the timeline, muted, following the playhead
function pjRef() {
  const r = PJ.p && PJ.p.reference, v = $("pjvideo"), on = !!(r && r.artifact && (r.kind || "video") === "video");
  $("pjref").hidden = !on;
  if (!on) { if (v.getAttribute("src")) { v.pause(); v.removeAttribute("src"); v.load(); } return; }
  const src = artUrl(r.artifact, "/audio");
  if (v.getAttribute("src") !== src) { v.src = src; v.addEventListener("loadedmetadata", () => { v.currentTime = Math.min(PJ.t, v.duration || 0); }, {once: true}); }
  $("pjrefname").textContent = r.name || "";
}
function pjVideo(play) {
  const v = $("pjvideo"); if ($("pjref").hidden || !v.getAttribute("src")) return;
  try { v.currentTime = Math.min(PJ.t, v.duration || PJ.t); } catch (e) { /* not loaded yet */ }
  if (play && PJ.t < (v.duration || Infinity)) v.play().catch(() => {}); else v.pause();
}
function pjVideoSync() {
  const v = $("pjvideo"); if ($("pjref").hidden || v.readyState < 2) return;
  if (PJ.t >= (v.duration || 0)) { if (!v.paused) v.pause(); return; }
  if (Math.abs(v.currentTime - PJ.t) > 0.2) v.currentTime = PJ.t;
  if (v.paused) v.play().catch(() => {});
}
