// The shortcuts that work everywhere, on a Mac with ⌘ and elsewhere with Ctrl. Not Ctrl+Shift+I (the browser's own tools),
// and nothing with Ctrl+Alt: AltGr types letters with it.
function studioKey(e, k) {
  if (e.metaKey) return e.ctrlKey ? {s: "sidebar", i: "inspector", ".": "stop"}[k] : {Enter: "generate", ".": "stop"}[k];
  if (!MAC && e.ctrlKey && !e.altKey && !e.shiftKey) return {Enter: "generate", ".": "stop", b: "sidebar", i: "inspector"}[k];
}
const STUDIO_KEYS = {generate: () => genAll(), stop: () => stopAll(), sidebar: () => toggleSidebar(), inspector: () => toggleInspector()};
document.addEventListener("keydown", e => {
  if (document.querySelector("dialog[open]")) return;
  if (e.target.closest?.("audio,video")) return;  // leave Space and seeking to native media controls
  if (e.target.closest && e.target.closest("#editsheet")) return;  // the editor in a line handles its own keys  // a sheet handles its own keys (Esc closes it)
  const t = e.target, typing = t.closest?.("input, textarea, select, [contenteditable=true]");
  const k = e.key.length === 1 ? e.key.toLowerCase() : e.key;
  if (k === "Escape" && floatingSidebar() && !e.isComposing && !e.defaultPrevented && !t.closest?.("[popover]")) {
    e.preventDefault(); setSidebar(false, true); return;
  }
  const command = studioKey(e, k);
  // Don't send Delete or generation shortcuts to hidden editors.
  if (document.body.dataset.workspace === "review" && !document.body.classList.contains("exportsmode") && !["stop", "sidebar"].includes(command)) return;
  if (command && !(command === "generate" && t.id === "src")) {
    e.preventDefault(); if (!e.repeat) STUDIO_KEYS[command](); return;  // held down, it would start and stop by turns
  }
  if (floatingSidebar()) return;  // never send library keystrokes to the covered editor
  if (typing) { if (e.key === "Escape" && t.classList.contains("txt")) { t.blur(); select(SEL[MODE], true); } return; }
  if (document.body.classList.contains("exportsmode")) {  // Space plays or pauses the export that is open
    if (!(e.metaKey || e.ctrlKey || e.altKey) && e.key === " " && EX.id && !["BUTTON", "A"].includes(t.tagName)) { e.preventDefault(); exPlay(EX.id); }
    return;
  }
  if ((pjShown() || abClipSel() || (abPj() && t.closest?.("#abstrip"))) && k === "z" && (e.metaKey || e.ctrlKey) && !e.altKey && !e.shiftKey && pjUndoAvailable()) {
    e.preventDefault(); if (!e.repeat) pjEditAudio("undo"); return;
  }
  if (PJ.listen && (k === "Escape" || k === " ")) { e.preventDefault(); pjPause(); return; }
  if (pjShown()) { if (!(e.metaKey || e.ctrlKey || e.altKey) && !(t.tagName === "BUTTON" && (e.key === " " || e.key === "Enter"))) pjKey(e); return; }
  if (e.metaKey || e.ctrlKey || e.altKey) return;
  if (t.closest?.("#abstrip") && abKey(e)) return;  // the chapter's strip: its clips
  const L = lines(), i = SEL[MODE], onButton = t.tagName === "BUTTON" || t.tagName === "A" || t.tagName === "SUMMARY";
  if (e.key === "?") { e.preventDefault(); openSheet("keys"); return; }
  if (k === "r") { e.preventDefault(); openAdd("record"); return; }
  if (k === "b" && MODE === "book" && BOOKCH) { e.preventDefault(); openBookSheet(BOOKCH.book.id); return; }
  if (k === "s" && L.length) { e.preventDefault(); openSpeakers(L[i]?.label || L[i]?.voice); return; }
  if (e.key === "Escape") { if (PLAYALL) { e.preventDefault(); stopPlayAll(); } else if (!PLAYER.paused) { e.preventDefault(); PLAYER.pause(); } return; }
  if (!L.length) return;
  if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); select(i + (e.key === "ArrowDown" ? 1 : -1), true); return; }
  if (onButton && (e.key === " " || e.key === "Enter")) return;  // the button itself
  if (e.key === " ") { e.preventDefault(); play(i); }
  else if (e.key === "Enter") { e.preventDefault(); const x = $("ln" + i)?.querySelector(".txt"); if (x) { x.focus(); getSelection().selectAllChildren(x); getSelection().collapseToEnd(); } }
  else if (k === "g" && !L[i].busy) gen(i, true);
  else if (k === "e" && !L[i].busy) { e.preventDefault(); openEdit(i); }
  else if (k === "d") directLine(i);
  else if (k === "o" && L[i].orig) playUrl(L[i].orig, i);
  else if (k === "c") openRefs(L[i].voice, i);
});
addEventListener("resize", () => { if (floatingSidebar() && !document.activeElement?.closest("#sidebar")) setSidebar(false); });
document.addEventListener("focusin", e => {
  if (floatingSidebar() && !e.target.closest("#sidebar, [popover], dialog")) setSidebar(false);
});
document.addEventListener("pointerdown", e => {  // narrow window: a click outside a floating pane closes it
  // the path as dispatched: a handler below may have redrawn what was clicked (the editor's words), leaving e.target detached
  const within = sel => e.composedPath().some(n => n.nodeType === 1 && n.matches(sel));
  if (floatingSidebar() && !within("#sidebar, #sidebtn, #sidebtn3, #sidebtn4, [popover], dialog")) setSidebar(false);
  if (innerWidth <= 1100 && document.body.classList.contains("insp") && !within("#inspector, #inspbtn, .ln, #projview, #abstrip, [popover], dialog")) setPanes(!document.body.classList.contains("noside"), false);
});
setPanes(narrow() ? false : pref("side") !== "0", innerWidth > 1100 && (pref("insp") ? pref("insp") === "1" : innerWidth >= 1280));
