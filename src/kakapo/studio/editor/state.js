const COLORS = ["#8e8e93","#0a7aff","#f27c00","#24a148","#a550d6","#e8336a","#1594b4","#5e5ce6","#a2845e","#b8860b"];
const $ = id => document.getElementById(id);
let INFO = null, MODE = "sample", LINES = {sample: [], own: [], book: []}, DEFAULT_REF = {}, BUSY = false, STOP = false;
const SEL = {sample: 0, own: 0, book: 0};  // the selected line of each chapter (it drives the inspector and the keyboard)
let PLAY_I = null;                 // the line the player is playing (null: a sample or a clip)
// the chapter's timeline strip (below the Projects view): open (remembered), the layout last read, its project of Music
// and Sounds (pid), zoom and pixels per second, the playhead (t) and the music playing under the narration (mus)
const AB = {open: false, lay: null, err: null, none: false, sig: "", gen: 0, pid: null, zoom: 1, pps: 40, t: 0, raf: 0, timer: 0, mus: null, fsig: "", ftimer: 0};
const color = v => { const i = INFO ? INFO.voices.findIndex(x => x.name === v) : -1; return COLORS[(i < 0 ? 0 : i) % COLORS.length]; };
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const q = s => esc(JSON.stringify(s ?? null));  // a JS string literal inside an HTML attribute
const ic = (n, cls = "") => `<svg class="i ${cls}" aria-hidden="true"><use href="#i-${n}"/></svg>`;
function toast(m, ms = 2600) {  // a HUD message; a manual popover, so it shows above an open sheet too
  const t = $("toast"); t.textContent = m; clearTimeout(t._h);
  try { if (t.matches(":popover-open")) t.hidePopover(); t.showPopover(); } catch (e) { /* no popover support: shown in place */ }
  requestAnimationFrame(() => t.classList.add("on"));
  t._h = setTimeout(() => { t.classList.remove("on"); t._h = setTimeout(() => { try { t.hidePopover(); } catch (e) { /* closed */ } }, 250); }, ms);
}
const api = async (url, body) => { const r = await fetch(url, body ? {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)} : {}); if (!r.ok) throw srvError((await r.json().catch(() => ({}))).detail, r.statusText); return r.json(); };
const lines = () => LINES[MODE];
const pref = (k, v) => {
  try {
    if (v === undefined) return localStorage.getItem("studio." + k);
    localStorage.setItem("studio." + k, v);
  } catch (e) { return null; }
  if (globalThis.kakapoDesktop && k !== "ownmoved") desktopPreference(k, String(v));
};
