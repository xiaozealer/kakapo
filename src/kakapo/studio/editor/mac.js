// in Kakapo.app the top bars are the window's title bar: a press on one moves the window, a double click zooms it
// (the app does both; scripts/mac/Kakapo.swift). The controls in the bars work as everywhere. The page tells the app
// that it has these bars ("bars"); the app then drops the window's own title bar and sets .macapp (the styles above).
const APPHOST = window.webkit?.messageHandlers?.app;
if (APPHOST) {
  APPHOST.postMessage({do: "bars"});
  /** @param {MouseEvent} e */
  const onBar = e => e.target instanceof Element && e.button === 0 && document.documentElement.classList.contains("macapp") && e.target.closest(".side-top, .toolbar, .insp-top")
    && !e.target.closest("button, a, input, select, textarea, [contenteditable=true]");
  document.addEventListener("mousedown", e => { if (e.detail === 1 && onBar(e)) APPHOST.postMessage({do: "drag"}); });
  document.addEventListener("dblclick", e => { if (onBar(e)) APPHOST.postMessage({do: "zoom"}); });
}
