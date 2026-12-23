// Use the timeline's origin for zoomed and horizontally scrolled tracks, including trimmed clips.
function pjTimeAt(inner, x) {
  const pps = inner.classList.contains("chapter") ? AB.pps : PJ.pps;
  return Math.max(0, (x - inner.getBoundingClientRect().left - PJ_HEAD) / pps);
}
// Leave the thin line transparent to right-click, range selection and clip trim handles.
function pjOnHead(e, inner) {
  if (e.shiftKey || e.metaKey || e.ctrlKey || e.target.closest(".pj-th, .pj-corner, .pj-addrow, .pj-handle, .pj-gain")) return false;
  const head = inner.querySelector(".pj-playhead");
  if (!head) return false;
  const rect = head.getBoundingClientRect();
  // At time zero the line and the leading trim handle coincide. Keep the grip available beside the line.
  const radius = e.target.closest(".pj-edge") ? 1.5 : e.pointerType === "touch" ? 12 : 6;
  return Math.abs(e.clientX - rect.left - rect.width / 2) <= radius;
}
function pjScrub(e, inner, put, finish) {
  e.preventDefault();
  inner.classList.add("scrubbing");
  inner.setPointerCapture(e.pointerId);
  let dragged = false;
  const mv = ev => {
    if (ev.pointerId !== e.pointerId) return;
    if (Math.abs(ev.clientX - e.clientX) >= 3 || Math.abs(ev.clientY - e.clientY) >= 3) dragged = true;
    put(pjTimeAt(inner, ev.clientX));
  };
  const up = ev => {
    if (ev.pointerId != null && ev.pointerId !== e.pointerId) return;
    inner.classList.remove("scrubbing", "near-head");
    inner.removeEventListener("pointermove", mv);
    inner.removeEventListener("pointerup", up);
    inner.removeEventListener("pointercancel", up);
    inner.removeEventListener("lostpointercapture", up);
    removeEventListener("blur", up);
    if (inner.hasPointerCapture(e.pointerId)) inner.releasePointerCapture(e.pointerId);
    if (!inner.isConnected) return;
    if (ev.type === "pointerup") mv(ev);
    finish(ev.type === "pointerup", dragged);
  };
  inner.addEventListener("pointermove", mv);
  inner.addEventListener("pointerup", up);
  inner.addEventListener("pointercancel", up);
  inner.addEventListener("lostpointercapture", up);
  addEventListener("blur", up);
  mv(e);
}
// ---- the pointer on the timeline: the ruler or an empty lane moves the playhead; a clip is selected and dragged along its
// lane or to another track; its edges trim it
function pjPointer(e) {
  if (e.button !== 0 || (e.ctrlKey && /Mac/.test(navigator.platform)) || !PJ.p) return;  // a control-click is a right click on a Mac: the menu's (pjContext)
  const inner = e.target.closest(".pj-inner"); if (!inner || e.target.closest(".pj-th, .pj-addrow, button, input")) return;
  const el = e.target.closest(".pj-clip"), onHead = pjOnHead(e, inner);
  const pick = () => {
    pjSelect(el.dataset.cid); window.dispatchEvent(new Event("studio:pick"));
    el.focus({preventScroll: true});
  };
  if (!el || onHead) {
    if (!onHead && !e.target.closest(".pj-ruler")) pjSelect(null);
    const was = PJ.playing, pid = PJ.id;
    if (was) pjPause(true);
    pjScrub(e, inner, pjSeek, (released, dragged) => {
      if (PJ.id !== pid || !pjShown()) return;
      if (released && !dragged && el && pjClip(el.dataset.cid)) { pick(); pjShowInsp(); }
      if (released && was && PJ.t < pjTotal()) pjPlay(PJ.t);
    });
    return;
  }
  const c = pjClip(el.dataset.cid); if (!c) return;
  if (e.metaKey || e.ctrlKey) {
    e.preventDefault();
    pjToggleMerge(c);
    return;
  }
  const clickedAt = pjTimeAt(inner, e.clientX);
  e.preventDefault(); pick();
  const click = () => {
    if (PJ.sel !== c.id || pjClip(c.id) !== c) return;
    if (!e.shiftKey) {
      if (pjShown()) pjSeek(clickedAt);
      else { if (PJ.listen) pjPause(); abSeekClip(clickedAt); }
    }
    pjShowInsp();
  };
  if (pjLocked(pjTrackOf(c))) return click();
  if (c.locked) return click();
  if (pjCanEditAudio(c) && !e.target.closest(".pj-edge")) {
    if (e.target.closest(".pj-handle")) return pjDragClip(e, el, c, inner);
    if (e.target.closest(".pj-gain")) return pjGainDrag(e, el, c, click);
    if (!pjShown()) return click();
    // A click or scrub on audio cannot accidentally change its placement.
    return pjScrubAudio(e, inner);
  }
  const edge = e.target.dataset.edge, x0 = e.clientX, y0 = e.clientY, s0 = pjStart(c), d0 = pjDur(c), tr0 = pjTrim(c), full = pjFull(c);
  const st = {start: s0, dur: d0, trim: tr0, track: c.track};
  // A drag may temporarily reparent a clip. Return it to the position Vue
  // owns before committing the change, including when the request fails.
  const lane = el.parentElement, next = el.nextSibling, left = el.style.left, width = el.style.width;
  let moved = false;
  const mv = ev => {
    if (ev.pointerId !== e.pointerId) return;
    if (!moved && Math.abs(ev.clientX - x0) < 3 && Math.abs(ev.clientY - y0) < 3) return;
    if (!moved) { moved = true; PJ.drag = true; el.classList.add("dragging"); el.style.pointerEvents = "none"; }
    const dx = (ev.clientX - x0) / PJ.pps;
    if (edge === "l") { const d = Math.max(-tr0, -s0, Math.min(d0 - 0.1, dx)); Object.assign(st, {start: s0 + d, trim: tr0 + d, dur: d0 - d}); }
    else if (edge === "r") st.dur = Math.max(0.1, Math.min(full - tr0, d0 + dx));
    else {
      st.start = Math.max(0, s0 + dx);
      const row = document.elementFromPoint(ev.clientX, ev.clientY)?.closest(".pj-row");
      if (row && row.dataset.tid && row.dataset.tid !== st.track && !row.classList.contains("locked")) { st.track = row.dataset.tid; row.querySelector(".pj-lane").appendChild(el); }
    }
    el.style.left = st.start * PJ.pps + "px"; el.style.width = Math.max(6, st.dur * PJ.pps) + "px";
  };
  const up = ev => {
    if (ev.pointerId != null && ev.pointerId !== e.pointerId) return;
    removeEventListener("pointermove", mv); removeEventListener("pointerup", up);
    removeEventListener("pointercancel", up); removeEventListener("blur", up);
    const commit = ev.type === "pointerup" && pjClip(c.id) === c;
    if (!moved) return commit && click();
    PJ.drag = false; el.classList.remove("dragging"); el.style.pointerEvents = "";
    // Restore Vue's node order before applying the persisted drag result.
    if (lane !== el.parentElement) lane.insertBefore(el, next);
    el.style.left = left; el.style.width = width;
    if (!commit) return;
    const end0 = c.trim && c.trim.end_s != null ? +c.trim.end_s : null;
    const body = edge === "l" ? {start_s: r3(st.start), trim: {start_s: r3(st.trim), end_s: end0}}
      : edge === "r" ? {trim: {start_s: r3(tr0), end_s: r3(tr0 + st.dur)}}
      : {start_s: r3(st.start), ...(st.track !== c.track ? {track: st.track} : {})};
    pjClipSet(c.id, body);
  };
  addEventListener("pointermove", mv); addEventListener("pointerup", up);
  addEventListener("pointercancel", up); addEventListener("blur", up);
}
function pjScrubAudio(e, inner) {
  const was = PJ.playing, pid = PJ.id;
  if (was) pjPause(true);
  pjScrub(e, inner, pjSeek, released => {
    if (PJ.id !== pid || !pjShown()) return;
    if (released) pjShowInsp();
    if (was && PJ.t < pjTotal()) pjPlay(PJ.t);
  });
}
// A click still seeks. A vertical drag changes only this clip, once, on release.
function pjSetClipGain(cid, db) {
  const c = pjClip(cid);
  if (!c) return;
  if (!Number.isFinite(db) || db < -60 || db > 24) {
    if ($("pjc-gain")) $("pjc-gain").value = c.gain_db || 0;
    return;
  }
  if (db === (+c.gain_db || 0)) return;
  if (PJ.editingAudio) return;
  if (!pjCanEditAudio(c)) return pjClipSet(cid, {gain_db: db});
  return pjEditAudio("clip-gain", {gain_db: db}, c);
}
function pjGainDrag(e, el, c, click) {
  const line = el.querySelector(".pj-gain"), from = +c.gain_db || 0;
  let db = from, moving = false;
  function preview(value) {
    db = value;
    line.style.setProperty("--db", value);
    line.firstElementChild.textContent = fmtDb(value);
    if ($("pjc-gain") && PJ.sel === c.id) $("pjc-gain").value = value;
    line.setAttribute("aria-valuenow", value);
    line.setAttribute("aria-valuetext", fmtDb(value));
    const node = PJ.nodes.find(n => n.clipId === c.id);
    if (node) node.adjust.gain.setTargetAtTime(dbGain(value - from), pjCtx().currentTime, .01);
  }
  function move(ev) {
    if (ev.pointerId !== e.pointerId) return;
    const dy = e.clientY - ev.clientY;
    if (!moving && Math.abs(ev.clientX - e.clientX) >= 4 && Math.abs(ev.clientX - e.clientX) > Math.abs(dy)) {
      finish({type: "cancel"});
      if (pjShown()) pjScrubAudio(ev, el.closest(".pj-inner"));
      else abSeekClip(pjTimeAt(el.closest(".pj-inner"), ev.clientX));
      return;
    }
    if (!moving && Math.abs(dy) < 3) return;
    moving = PJ.drag = true;
    line.classList.add("changing");
    preview(Math.max(-60, Math.min(24, from + Math.round(dy / 2) / 2)));
  }
  function key(ev) {
    if (ev.key !== "Escape") return;
    ev.preventDefault(); ev.stopPropagation(); finish(ev);
  }
  function finish(ev) {
    if (ev.pointerId != null && ev.pointerId !== e.pointerId) return;
    removeEventListener("pointermove", move); removeEventListener("pointerup", finish);
    removeEventListener("pointercancel", finish); removeEventListener("blur", finish);
    removeEventListener("keydown", key, true);
    const commit = ev.type === "pointerup" && el.isConnected && pjClip(c.id) === c;
    if (!moving) { if (commit) click(); return; }
    const value = db;
    PJ.drag = false; line.classList.remove("changing");
    preview(from);
    if (commit) pjSetClipGain(c.id, value);
    else pjRefreshTimeline();
  }
  addEventListener("pointermove", move); addEventListener("pointerup", finish);
  addEventListener("pointercancel", finish); addEventListener("blur", finish);
  addEventListener("keydown", key, true);
}
// A ghost follows the pointer. Vue keeps ownership of the original waveform and its lane.
function pjDragClip(e, el, c, inner) {
  const box = inner.parentElement, origin = pjStart(c), initialScroll = box.scrollLeft;
  let ghost, target, drop, scrollFrame, pointer;
  function show(ev) {
    target?.classList.remove("pj-target");
    const below = document.elementFromPoint(ev.clientX, ev.clientY);
    const row = below?.closest(".pj-row, .pj-addrow");
    const tr = pjTracks().find(t => t.id === row?.dataset.tid);
    const fresh = row?.classList.contains("pj-addrow") || (below === box && ev.clientY >= inner.getBoundingClientRect().bottom);
    const valid = tr && !pjLocked(tr) && !tr.hidden && tr.layout === "anchored";
    drop = null; target = null;
    if (fresh || (valid && inner.contains(row))) {
      target = fresh ? inner.querySelector(".pj-addrow") : row;
      const dx = ev.clientX - e.clientX + box.scrollLeft - initialScroll;
      const start = !fresh && tr.id === c.track && Math.abs(dx) >= 4 ? r3(Math.max(0, origin + dx / PJ.pps)) : undefined;
      drop = {track: fresh ? null : tr.id, start};
      target?.classList.add("pj-target");
      ghost.textContent = (fresh ? t("New track") : tr.name) + " · " + evClock(start ?? origin);
    } else ghost.textContent = t("Cannot move here");
    ghost.style.left = Math.max(0, Math.min(innerWidth - ghost.offsetWidth - 5, ev.clientX + 12)) + "px";
    ghost.style.top = Math.min(innerHeight - ghost.offsetHeight, ev.clientY + 14) + "px";
  }
  function scroll() {
    if (!ghost) return;
    const r = box.getBoundingClientRect(), y = pointer.clientY;
    const step = y < r.top + 38 ? -10 : y > r.bottom - 28 ? 10 : 0;
    if (step && y >= r.top && y <= r.bottom && pointer.clientX >= r.left && pointer.clientX <= r.right) {
      box.scrollTop += step; show(pointer);
    }
    scrollFrame = requestAnimationFrame(scroll);
  }
  function move(ev) {
    if (ev.pointerId !== e.pointerId) return;
    pointer = ev;
    if (!ghost) {
      if (Math.hypot(ev.clientX - e.clientX, ev.clientY - e.clientY) < 4) return;
      PJ.drag = true;
      ghost = document.createElement("div"); ghost.className = "pj-move-preview";
      document.body.append(ghost);
      el.classList.add("dragging"); box.classList.add("pj-moving");
      scrollFrame = requestAnimationFrame(scroll);
    }
    show(ev);
  }
  function key(ev) {
    if (ev.key !== "Escape") return;
    ev.preventDefault(); ev.stopPropagation(); finish(ev);
  }
  function finish(ev) {
    if (ev.pointerId != null && ev.pointerId !== e.pointerId) return;
    removeEventListener("pointermove", move); removeEventListener("pointerup", finish);
    removeEventListener("pointercancel", finish); removeEventListener("blur", finish);
    removeEventListener("keydown", key, true);
    const commit = ev.type === "pointerup" && pjCanEditAudio(c) && pjClip(c.id) === c && el.isConnected;
    if (!ghost) { if (commit) pjShowInsp(); return; }
    if (commit) show(ev);
    cancelAnimationFrame(scrollFrame);
    PJ.drag = false; ghost.remove(); target?.classList.remove("pj-target");
    el.classList.remove("dragging"); box.classList.remove("pj-moving");
    if (commit && drop) pjMoveClip(c.id, drop.track, drop.start);
    else pjRefreshTimeline();
  }
  addEventListener("pointermove", move); addEventListener("pointerup", finish);
  addEventListener("pointercancel", finish); addEventListener("blur", finish);
  addEventListener("keydown", key, true);
}
// ---- a track moved up or down by its grip, on the Projects timeline and the chapter strip alike: dragged (the rows it
// passes make room for it), or ↑ ↓ on the grip
function pjGrip(e) {
  const g = e.target.closest(".pj-grip"); if (!g || e.button !== 0 || !PJ.p) return;
  e.preventDefault(); e.stopPropagation(); g.focus({preventScroll: true});
  const row = g.closest(".pj-row"), rows = [...row.parentElement.querySelectorAll(".pj-row[data-tid]")], from = rows.indexOf(row);
  const mids = rows.map(r => { const b = r.getBoundingClientRect(); return b.top + b.height / 2; }), h = row.offsetHeight, y0 = e.clientY;
  let to = from;
  PJ.drag = true; row.classList.add("moving"); rows.forEach(r => { if (r !== row) r.classList.add("making-room"); });
  const mv = ev => {
    const dy = ev.clientY - y0, y = mids[from] + dy;
    to = mids.filter((m, k) => k !== from && m < y).length;  // its place among the others
    row.style.transform = `translateY(${dy}px)`;
    rows.forEach((r, k) => { if (r !== row) r.style.transform = k > from && k <= to ? `translateY(${-h}px)` : k < from && k >= to ? `translateY(${h}px)` : ""; });
  };
  const up = () => {
    removeEventListener("pointermove", mv); removeEventListener("pointerup", up);
    PJ.drag = false; rows.forEach(r => { r.style.transform = ""; r.classList.remove("moving", "making-room"); });
    if (to !== from) pjMoveTrack(row.dataset.tid, to);
  };
  addEventListener("pointermove", mv); addEventListener("pointerup", up);
}
function pjGripKey(e) {
  const g = e.target.closest(".pj-grip"); if (!g || !(e.key === "ArrowUp" || e.key === "ArrowDown")) return;
  e.preventDefault(); e.stopPropagation();  // not the view's own keys
  const tid = g.closest(".pj-row").dataset.tid, i = pjTracks().findIndex(x => x.id === tid);
  pjMoveTrack(tid, i + (e.key === "ArrowUp" ? -1 : 1));
}
function pjKey(e) {  // keys of the project view (not while typing)
  if (e.key === " ") { e.preventDefault(); pjToggle(); }
  else if ((e.key === "Delete" || e.key === "Backspace") && PJ.sel) {
    e.preventDefault(); const c = pjClip(PJ.sel), tr = c && pjTrackOf(c);
    if (pjLocked(tr)) toast(ts(tr.locked)); else pjDelClip(PJ.sel);
  }
  else if (e.key === "Escape") { if (PJ.playing) pjPause(); else pjSelect(null); }
  else if (e.key === "Home") { e.preventDefault(); pjSeek(0); }
  else if (e.key === "ArrowLeft" || e.key === "ArrowRight") { e.preventDefault(); pjSeek(PJ.t + (e.key === "ArrowLeft" ? -5 : 5)); }
}
// ---- the inspector for the selected clip: the same panel and sections as for a line
const DIR_LABEL = () => ({"voice.refs": t("the reference voice"), pitch_shift: t("the pitch shift"), style_text: t("the description of the delivery"), mood: t("the mood"), "mood.primary": t("the mood"), "mood.intensity": t("how strong the mood is"),
  "mood.secondary": t("the second mood"), "mood.mix": t("the mix of the two moods"), exemplar: t("the example clip"), events: t("the sighs and laughs"),
  strength: t("the strength"), takes: t("the number of takes"), voice: t("the voice")});
const andList = a => a.length < 2 ? a[0] || "" : a.slice(0, -1).join(t(", ")) + t(" and ") + a[a.length - 1];
function conversionNote(drift) {
  if (drift.kind === "quiet") return t("Check the vocal around {time}. A phrase became much quieter. Try another reference or model.",
    {time: mmss(drift.start_s)});
  return t("Check pitch around {time}. The vocal may be off by {shift} semitones.",
    {time: mmss(drift.start_s), shift: Math.abs(drift.semitones)});
}
function lowerText(lw) {  // what a model did with the direction it was given (a result's "lowering"), as one sentence
  if (!lw) return "";
  const L = DIR_LABEL(), nm = k => L[k] || k;
  const ax = lw.approximated || {}, appr = Array.isArray(ax) ? ax.map(nm) : Object.entries(ax).map(([k, how]) => how ? t("{what} ({how})", {what: nm(k), how: ts(how)}) : nm(k));
  const parts = [(lw.applied || []).length && t("followed {list}", {list: andList(lw.applied.map(nm))}), appr.length && t("approximated {list}", {list: andList(appr)}),
    (lw.dropped || []).length && t("left out {list}", {list: andList(lw.dropped.map(nm))})].filter(Boolean);
  if (!parts.length) return t("The model was given no direction.");
  const join = parts.length < 2 ? parts[0] : parts.slice(0, -1).join(t("clause|, ")) + t("clause| and ") + parts[parts.length - 1];
  return t("The model {what}.", {what: join});
}
const pjOpLabel = op => ({speak: t("speaking the text"), separate: t("separating voice and music"), enhance: t("cleaning up a recording"),
  transcribe: t("writing down what is said"), translate: t("translating"), convert_voice: t("converting the voice"), music: t("making music"),
  sfx: t("making a sound effect")}[String(op || "").split("/")[0]] || op || "");
const PJ_NAMES = {};  // plugin id -> the model's name, as the jobs, the capabilities and the plugins list name them
const pjRemoteMark = words => `<span class="tag pj-remote" title="${t("The text and audio of this step left this computer")}">${esc(words)}</span>`;
function pjModelName(id) {
  const pid = String(id || "").split("@")[0], c = Object.values(PJ.caps || {}).find(x => x && x.plugin === pid);
  return c && c.name ? c.name : PJ_NAMES[pid] || pid;
}
function pjTakeLabel(a, index) {
  const provider = pjModelName(a?.plugin);
  const info = a?.origin === "imported" ? t("Imported")
    : provider === a?.plugin?.split("@")[0] && a?.licence?.name ? a.licence.name : provider;
  const duration = a?.dur ? `<span class="small pj-take-dur">${esc(secs(+a.dur))}</span>` : "";
  return `<span class="pj-take-title">${t("Take {n}", {n: index + 1})}${duration}</span>`
    + (info ? `<span class="small pj-take-info" title="${esc(info)}">${esc(info)}</span>` : "");
}
function pjOrigin(a) {
  if (!a) return `<div class="small"><span class="spin"></span></div>`;
  if (a.failed) return `<div class="small">${t("Where this audio came from is not known.")}</div>`;
  const when = a.made ? new Date(a.made).toLocaleString(LANG === "zh" ? "zh-CN" : "en-US", {month: "short", day: "numeric", hour: "2-digit", minute: "2-digit"}) : "";
  const fmt = [a.sample_rate ? `${a.sample_rate} Hz` : "", a.channels ? tn(a.channels, "mono", "{n} channels") : ""].filter(Boolean).join(" · ");
  const kv = rows => `<div class="kv">${rows.filter(r => r[1]).map(([k, v]) => `<span>${k}</span><span>${esc(v)}</span>`).join("")}</div>`;
  if (a.origin === "made") {
    const nat = (a.lowering && a.lowering.native) || {}, native = Object.entries(nat).filter(([k, v]) => k !== "host" && k !== "route" && typeof v === "string" && v).map(([, v]) => v).join(" ");
    const provider = PJ.plugs?.find(p => p.id === String(a.plugin || "").split("@")[0]);
    const task = provider?.named_only?.includes(a.op) && provider.tasks?.length === 1 ? loc(provider.tasks[0].title).replace(/…$/, "") : "";
    const away = a.variant === "remote" ? pjRemoteMark(t("Made on {host}", {host: nat.host || t("another computer")})) : "";
    return `<div class="small" style="line-height:1.5">${esc(t("Made with {model}: {what}.", {model: pjModelName(a.plugin) || t("a model"), what: task || pjOpLabel(a.op)}))}${away ? " " + away : ""}</div>
      ${kv([[t("Model"), [pjModelName(a.plugin), a.variant !== "remote" && a.variant].filter(Boolean).join(" · ")], [t("Made"), when], [t("Took"), a.secs ? secs(+a.secs) : ""], [t("Format"), fmt]])}
      ${a.lowering && (!task || a.lowering.applied?.length || a.lowering.dropped?.length || Object.keys(a.lowering.approximated || {}).length) ? `<div class="small" style="line-height:1.5">${esc(lowerText(a.lowering))}</div>` : ""}
      ${a.lowering?.conversion_warning ? `<div class="warn">${esc(conversionNote(a.lowering.conversion_warning))}</div>` : ""}
      ${native ? `<div class="small">${t("What the model was given")}</div><div class="quote">${esc(native)}</div>` : ""}`;
  }
  return `<div class="small" style="line-height:1.5">${esc(a.origin === "legacy" ? t("Made by an earlier version of the studio.") : t("Imported from {name}.", {name: a.name || t("a file")}))}</div>
    ${kv([[t("Added"), when], [t("Format"), fmt]])}
    ${a.lowering ? `<div class="small" style="line-height:1.5">${esc(lowerText(a.lowering))}</div>` : ""}`;
}
// whose recording an imported take is (docs/LICENSING.md): stated by the user, kept on the artifact's record
const PJ_BASIS = () => ({unknown: t("Not stated"), mine: t("Mine"), licensed: t("Licensed to me"), consent: t("Used with the speaker's consent")});
function pjRights(key, a) {
  if (!a || a.failed || a.origin === "made") return "";
  const r = a.rights || {}, basis = r.basis || "unknown", B = PJ_BASIS();
  return `<div class="isec"><h3>${t("Whose Recording")}</h3>
    <div class="small" style="line-height:1.5">${esc(basis === "unknown" ? t("No one has said whose recording this is. Audio made from it can be used commercially only once you have.") : t("You said this recording is: {basis}.", {basis: B[basis] || basis}))}</div>
    <div class="kv"><label for="pjc-basis">${t("basis|Recording")}</label><select class="field" id="pjc-basis" onchange="pjSetRights(${q(key)}, this.value, $('pjc-note').value)">
        ${Object.entries(B).map(([k, v]) => `<option value="${k}"${k === basis ? " selected" : ""}>${esc(v)}</option>`).join("")}</select>
      <label for="pjc-note">${t("Note")}</label><input class="field" id="pjc-note" maxlength="2000" value="${esc(r.note || "")}" placeholder="${t("Who recorded it, the licence, where the consent is kept")}"
        onchange="pjSetRights(${q(key)}, $('pjc-basis').value, this.value)" onkeydown="if (event.key === 'Enter') this.blur()"></div></div>`;
}
async function pjSetRights(key, basis, note) {
  try { PJ_ART_V[key] = await pjApi("PATCH", artUrl(key, "/rights"), {basis, note: note || ""}); PJ_ART[key] = Promise.resolve(PJ_ART_V[key]); }
  catch (e) { toast(t("Could not save the change: {err}", {err: e.message}), 5000); }
  renderInspector();
  if ($("licsheet").open) openLicence();
}
// Update save feedback without replacing a focused textarea or its IME session.
function pjTextStatus() {
  const warning = $("pjc-unsaved");
  if (!warning || PJ.inspFor !== PJ.id + "/" + PJ.sel) return;
  const edit = pjTextEdit(PJ.sel), error = edit?.error;
  if (!error && warning.contains(document.activeElement)) $("pjc-text").focus({preventScroll: true});
  warning.hidden = !error;
  warning.firstElementChild.textContent = error || "";
  $("pjc-gen").disabled = !!(error || edit?.pending) || pjClipBusy(PJ.sel) || !$("pjc-text").value.trim();
}
// a clip that holds words (speech) or a description (music, effects), and a clip's transcript
function pjWords(c) {
  const pl = c.payload || {}, why = pjClipState(c), busy = pjClipBusy(c.id);
  if (c.kind === "speech") {
    const text = pjTextEdit(c.id)?.text ?? pl.text ?? "";
    return `<div class="isec"><h3>${t("Text")}</h3>
      ${why ? `<div class="small${c.status === "failed" || pjOver(c) > 0.05 ? " warn" : ""}" style="line-height:1.5">${esc(why)}</div>` : ""}
      <textarea class="field" id="pjc-text" rows="4" aria-label="${t("Text")}" oninput="pjText(${q(c.id)}, this.value)">${esc(text)}</textarea>
      <div id="pjc-unsaved" hidden><div class="warn" role="alert"></div>
        <button class="btn" onclick="pjTextSave(pjTextEdit(${q(c.id)}))">${t("Try Again")}</button>
        <button class="link" onclick="pjDiscardText(${q(c.id)})">${t("Discard")}</button></div>
      <div class="inline"><button class="btn primary" id="pjc-gen" ${busy || !text.trim() ? "disabled" : ""} onclick="pjSpeak(${q(c.id)})">${busy ? `<span class="spin"></span>${t("Generating…")}` : (c.takes || []).length ? t("Generate Again") : t("Generate")}</button>
        <span class="small">${esc([pl.lang ? langName(pl.lang) : "", pl.fit_s ? t("to fit {s}", {s: secs(+pl.fit_s)}) : ""].filter(Boolean).join(" · "))}</span></div></div>`;
  }
  if (c.kind === "music" || c.kind === "effect") {
    return `<div class="isec"><h3>${t("Description")}</h3>${why ? `<div class="small warn" style="line-height:1.5">${esc(why)}</div>` : ""}
      ${pl.prompt ? `<div class="quote">${esc(pl.prompt)}</div>` : `<div class="small">${t("No description.")}</div>`}
      ${pl.lyrics ? `<div class="small">${t("Words sung")}</div><div class="quote">${esc(pl.lyrics)}</div>` : ""}</div>`;
  }
  return why ? `<div class="isec"><div class="small warn" style="line-height:1.5">${esc(why)}</div></div>` : "";
}
function pjTranscript(c) {
  const tr = pjHeard(c); if (!tr || !(tr.segments || []).length) return "";
  const at = PJ.t - pjStart(c) + pjTrim(c);
  const canCut = c.kind === "audio" && c.status === "ok" && !pjTrim(c) && c.trim?.end_s == null && !c.trim?.fade_out_s && tr.take === pjTake(c);
  const previous = tr.source_map ? c.takes.indexOf(tr.source_map.source) : -1;
  return `<div class="isec"><h3>${t("Transcript")}${tr.lang ? ` · ${esc(langName(tr.lang))}` : ""}</h3><div class="pj-segs">${tr.segments.map(s => `<button class="pj-seg${at >= +s.start && at < +s.end ? " on" : ""}"
      title="${t("Move the playhead here")}" onclick="pjSeg(${q(c.id)}, ${+s.start || 0})"><span class="num">${evClock(Math.max(0, +s.start - pjTrim(c)))}</span><span>${s.speaker ? `<b>${esc(s.speaker)}</b> ` : ""}${esc(s.text || "")}</span></button>`).join("")}</div>
      <div class="inline">
        <button class="btn" id="pjeditwords" onclick="pjEditWords(${q(c.id)})">${t("Edit Word by Word…")}</button>
        ${canCut ? `<button class="btn" onclick="pjTranscriptCuts(${q(c.id)})">${t("Edit transcript")}</button>
        ${previous >= 0 ? `<button class="btn" onclick="pjUndoCuts(${q(c.id)}, ${q(tr.take)}, ${q(tr.source_map.source)})">${t("Undo cuts")}</button>` : ""}` : ""}</div></div>`;
}
function pjUndoCuts(cid, take, source) {
  return pjSend("POST", "/clips/" + encodeURIComponent(cid) + "/transcript/undo", {take, source});
}
function pjTranscriptCuts(cid) {
  const clip = pjClip(cid), take = pjTake(clip), id = PJ.id;
  if (!take || pjLocked(pjTrackOf(clip))) return;
  pjPause(); pjAuditionStop();
  studioUI.views.transcript({
    base: pjUrl("/clips/" + encodeURIComponent(cid) + "/transcript/"), title: clip.name || t("Clip"),
    take, audio: artUrl(take, "/audio"), reload: () => { if (PJ.id === id) pjLoad(); }
  });
}
function pjSeg(cid, start) { const c = pjClip(cid); if (!c) return; pjSeek(pjStart(c) + Math.max(0, start - pjTrim(c))); renderInspector(); }
function pjPositionLabel(percent) {
  const n = Math.abs(percent);
  return percent < 0 ? t("Left {n}%", {n}) : percent > 0 ? t("Right {n}%", {n}) : t("Center");
}
function pjPositionControl(clip) {
  if (PJ.p?.channels !== 2) return "";
  const percent = Math.round((clip.pan || 0) * 100), label = pjPositionLabel(percent);
  return `<label for="pjc-pan">${t("Pan")}</label><span class="pj-ilvl"><input type="range" id="pjc-pan" min="-100" max="100"
    value="${percent}" aria-valuetext="${label}" title="${t("Double-click to center")}"
    oninput="this.setAttribute('aria-valuetext', this.nextElementSibling.textContent = pjPositionLabel(+this.value))"
    onchange="pjClipSet(${q(clip.id)}, {pan: +this.value / 100})" ondblclick="pjClipSet(${q(clip.id)}, {pan: 0})"><output>${label}</output></span>`;
}
const langName = code => { try { return new Intl.DisplayNames([LANG === "zh" ? "zh-CN" : "en"], {type: "language"}).of(code) || code; } catch (e) { return code; } };
function pjInspector() {
  studioUI.views.lineInspector(null);  // release the chapter's selected line and its audition
  $("pjinspbtn").setAttribute("aria-pressed", document.body.classList.contains("insp"));
  const box = $("insp"); if (!document.body.classList.contains("insp")) return;
  const c = PJ.sel && pjClip(PJ.sel);
  if (!c) { $("insptitle").textContent = t("Inspector"); $("inspsub").textContent = ""; setHtml(box, `<div class="noselect">${t("No Selection")}</div>`); return; }
  const clip = PJ.id + "/" + c.id;
  const active = PJ.inspFor === clip && box.contains(document.activeElement) ? document.activeElement : null;
  if (active?.matches("textarea, input:not([type=range]), select")) return;  // not while its text is being typed
  PJ.inspFor = clip;
  const tr = pjTrackOf(c), takes = c.takes || [], ch = Math.max(0, Math.min(c.chosen || 0, takes.length - 1)), key = takes[ch];
  $("insptitle").textContent = t("Clip"); $("inspsub").textContent = tr ? tr.name : "";
  if (pjLocked(tr)) {  // a chapter's line: what it is and its takes to listen to; it is changed in the book
    const a = key && PJ_ART_V[key];
    setHtml(box, `<div class="isec"><h3>${t("Clip")}</h3>
        <div class="kv"><span>${t("Name")}</span><span>${esc(c.name || t("Clip"))}</span>
          <span>${t("Start")}</span><span class="num">${secs(pjStart(c))}</span>
          <span>${t("Length")}</span><span class="num">${secs(pjDur(c))}</span></div>
        <div class="pj-locknote">${ic("lock")} ${esc(ts(tr.locked))}</div></div>
      <div class="isec"><h3>${t("Takes")}</h3>
        ${key ? `<div class="pj-takes"><div class="pj-take on">
          <button class="ib sm" title="${t("Listen to this take alone")}" aria-label="${t("Listen to this take alone")}" onclick="pjAudition(${q(key)})">${ic(PJ.aud === key ? "pause" : "play")}</button>
          <span class="nm">${pjTakeLabel(a, ch)}</span>
          <span class="pj-chosen">${ic("check")}${t("In use")}</span></div></div>`
        : `<div class="small">${t("Its line has no audio yet: make it in the book.")}</div>`}</div>
      <div class="isec"><h3>${t("Source")}</h3>${key ? pjOrigin(a) : `<div class="small">${t("Where this audio came from is not known.")}</div>`}</div>
      ${key ? pjRights(key, a) : ""}`);
    if (key && !a) pjArt(key).then(() => { if (pjShown() && PJ.sel === c.id) renderInspector(); });
    return;
  }
  // Preserve focused fields as take metadata arrives.
  const controls = `<div class="pj-tools"></div><div class="isec"><h3>${t("Clip")}</h3>
      <div class="kv"><label for="pjc-name">${t("Name")}</label><input class="field" id="pjc-name" value="${esc(c.name || "")}" maxlength="80"
          onchange="pjClipSet(${q(c.id)}, {name: this.value.trim()})" onkeydown="if (event.key === 'Enter') this.blur()">
        <label for="pjc-start">${t("Start")}</label><span class="inline"><input class="field num" type="number" id="pjc-start" min="0" step="0.1" value="${pjStart(c).toFixed(2)}" style="width:96px"
          onchange="pjClipSet(${q(c.id)}, {start_s: Math.max(0, +this.value || 0)})"><span class="small">${t("seconds|s")}</span></span>
        <span>${t("Length")}</span><span class="num">${secs(pjDur(c))}</span>
        <label for="pjc-gain">${t("Level")}</label><span class="inline"><input class="field num" type="number" id="pjc-gain" min="-60" max="24" step="0.5" value="${+c.gain_db || 0}" title="${t("Double-click for 0 dB")}"
          onchange="pjSetClipGain(${q(c.id)}, this.valueAsNumber)" onkeydown="if (event.key === 'Enter') this.blur()" ondblclick="pjSetClipGain(${q(c.id)}, 0)"><span class="small">${t("dB")}</span></span>
        ${pjPositionControl(c)}</div></div><div class="pj-details"></div>`;
  const details = `${pjEditControls(c)}<div class="isec">${pjTakeHeading(c)}
      ${takes.length ? `<div class="pj-takes">${takes.map((k, j) => { const a = PJ_ART_V[k]; return `<div class="pj-take${j === ch ? " on" : ""}">
          <button class="ib sm" title="${t("Listen to this take alone")}" aria-label="${t("Listen to this take alone")}" onclick="pjAudition(${q(k)})">${ic(PJ.aud === k ? "pause" : "play")}</button>
          <span class="nm">${pjTakeLabel(a, j)}</span>
          ${j === ch ? `<span class="pj-chosen">${ic("check")}${t("In use")}</span>` : `<button class="btn" onclick="pjClipSet(${q(c.id)}, {chosen: ${j}})">${t("Use")}</button>`}
          ${pjRemoveTakeButton(c, j, j === ch)}</div>`; }).join("")}</div>`
        : `<div class="small">${t("This clip has no audio yet.")}</div>`}</div>
    <div class="isec"><h3>${t("Source")}</h3>${key ? pjOrigin(PJ_ART_V[key]) : `<div class="small">${t("Where this audio came from is not known.")}</div>`}</div>
    ${key ? pjRights(key, PJ_ART_V[key]) : ""}
    <div class="isec"><div class="inline"><button class="btn" onclick="pjDelClip(${q(c.id)})">${ic("trash")}${t("Delete Clip")}</button></div></div>`;
  const changed = setHtml(box, controls);
  const toolsChanged = setHtml(box.firstElementChild, pjWords(c) + pjTranscript(c));
  if (c.kind === "speech") pjTextStatus();
  setHtml(box.lastElementChild, details);
  if (active?.matches("input[type=range]")) {
    const slider = box.querySelector("#" + active.id);
    if (changed) slider?.focus({preventScroll: true});  // the saved level or position was read back
    if (toolsChanged) slider?.scrollIntoView({block: "nearest"});
  }
  takes.forEach(k => { if (!PJ_ART_V[k]) pjArt(k).then(() => { if ((pjShown() || abClipSel()) && PJ.sel === c.id) renderInspector(); }); });
  if (PJ.caps === undefined) pjCaps().then(() => { if (pjShown() || abClipSel()) renderInspector(); });
}
