// ---- panes, sheets, popovers
const narrow = () => innerWidth <= 860;
const floatingSidebar = () => narrow() && !document.body.classList.contains("noside");
const sidebarButtons = [$("sidebtn"), $("sidebtn3"), $("sidebtn4")];
function setSidebar(open, returnFocus = false) {
  const sidebar = $("sidebar"), restore = !open && narrow() && (returnFocus || sidebar.contains(document.activeElement));
  document.body.classList.toggle("noside", !open);
  sidebar.inert = !open;  // don't tab into the closing animation
  for (const button of sidebarButtons) {
    button.removeAttribute("aria-pressed");
    button.setAttribute("aria-controls", "sidebar");
    button.setAttribute("aria-expanded", open);
  }
  if (restore) sidebarButtons.find(b => b.getClientRects().length)?.focus({preventScroll: true});
}
function setPanes(side, insp) {
  setSidebar(side); document.body.classList.toggle("insp", insp);
  $("inspbtn").setAttribute("aria-pressed", insp);
  renderInspector();
}
function toggleSidebar() {
  const on = document.body.classList.contains("noside");
  setSidebar(on);
  if (!narrow()) pref("side", on ? "1" : "0");
  else if (on) {
    // The library floats over the launcher and project name. Start at the current item, even in a long list.
    const active = $("sidebar").querySelector('#projlist [aria-current="page"], #tab-exports[aria-current="page"]');
    (active || $("studio-tools").querySelector("button") || $("tab-exports")).focus();
  }
}
let INSP_SHUT = false;  // the inspector was closed by hand: a click on a clip does not open it again
function toggleInspector() {
  if (document.body.classList.contains("assistant-open")) {
    window.dispatchEvent(new Event("studio:assistant"));
    if (document.body.classList.contains("insp")) return;
  }
  const on = !document.body.classList.contains("insp"); INSP_SHUT = !on; setPanes(!document.body.classList.contains("noside"), on); if (innerWidth > 1100) pref("insp", on ? "1" : "0"); }
function openSheet(id) { const d = $(id); if (!d.open) d.showModal(); }
function openPop(pop, anchor, align = "left") {
  if (pop.matches(":popover-open")) return pop.hidePopover();
  pop.style.transformOrigin = `top ${align === "center" ? "center" : align}`;  // it grows from the button that opened it
  pop.showPopover();
  const a = anchor.getBoundingClientRect(), w = pop.offsetWidth, h = pop.offsetHeight;
  let x = align === "center" ? a.left + a.width / 2 - w / 2 : align === "right" ? a.right - w : a.left;
  const up = a.bottom + 6 + h > innerHeight - 8 && a.top - 6 - h >= 8;  // no room below (a button at the window's foot): above it
  if (up) pop.style.transformOrigin = `bottom ${align === "center" ? "center" : align}`;
  pop.style.left = Math.max(8, Math.min(innerWidth - w - 8, x)) + "px"; pop.style.top = (up ? a.top - 6 - h : a.bottom + 6) + "px";
  pop.querySelector("button:not(:disabled), select")?.focus({preventScroll: true});
}
// whether a mouse button is down now: on macOS a right click (or Control-click) opens its menu as the button goes down
let PTR_DOWN = false;
addEventListener("pointerdown", () => { PTR_DOWN = true; }, true);
["pointerup", "pointercancel"].forEach(ev => addEventListener(ev, () => { PTR_DOWN = false; }, true));
function openPopAt(pop, x, y) {  // a menu where the pointer is (a right click), kept inside the window
  if (pop.matches(":popover-open")) pop.hidePopover();
  pop.style.transformOrigin = "top left";
  const show = () => {
    pop.showPopover();
    pop.style.left = Math.max(8, Math.min(innerWidth - pop.offsetWidth - 8, x)) + "px";
    pop.style.top = Math.max(8, Math.min(innerHeight - pop.offsetHeight - 8, y)) + "px";
    pop.querySelector("button:not(:disabled)")?.focus({preventScroll: true});
  };
  show();
  // the button's release, outside the menu, would close it again at once (WebKit, so Kakapo.app and Safari): a
  // menu that release closed is shown again before the next frame is drawn. A release on one of its items keeps it open
  if (PTR_DOWN) addEventListener("pointerup", () => requestAnimationFrame(() => { if (!pop.matches(":popover-open")) show(); }), {once: true, capture: true});
}
