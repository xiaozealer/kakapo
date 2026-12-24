// Timeline edits are local. Separate into Tracks is the independent model operation.
function pjCanEditTakes(c) {
  const tr = c && pjTrackOf(c);
  return (pjShown() || abPj()) && PJ.p?.edit_revision && tr && !pjLocked(tr) && !tr.hidden && !c.locked
    && c.kind !== "video" && pjTake(c);
}
function pjCanEditAudio(c) {
  return pjCanEditTakes(c) && pjTrackOf(c).layout === "anchored" && (!c.status || c.status === "ok") && pjDur(c) > 0;
}
function pjToggleMerge(c) {
  const first = pjClip(PJ.sel);
  if (!first) return pjSelect(c.id);
  if (!pjCanEditAudio(c) || !pjCanEditAudio(first) || c.track !== first.track) return toast(t("Choose playable audio clips on the same unlocked track."));
  const ids = new Set(PJ.extraClips || []);
  if (c.id === first.id) return pjSelect(c.id);
  if (ids.has(c.id)) ids.delete(c.id); else ids.add(c.id);
  PJ.extraClips = [...ids]; pjMarkSel(); renderInspector(); pjShowInsp();
}
function pjMergeIds(c) {
  if (PJ.extraClips?.length) return [c.id, ...PJ.extraClips];
  const ordered = pjTrackOf(c).clips.map(pjClip).filter(Boolean).sort((a, b) => pjStart(a) - pjStart(b));
  const next = ordered[ordered.indexOf(c) + 1];
  return pjCanEditAudio(next) ? [c.id, next.id] : [];
}
const pjMergeLabel = () => PJ.extraClips?.length ? t("Merge selected clips") : t("Merge with next clip");
function pjHasStems(c) {
  return (c.payload?.stem && typeof c.payload.source === "string")
    || Object.values(pjClips()).some(x => x.payload?.stem && x.payload.source === c.id);
}
function pjEditMenu(c) {
  if (!pjCanEditAudio(c)) return "";
  return (pjHasStems(c) ? `<button role="menuitem" data-do="solo-stems">${ic("tracks")}${t("Solo separated tracks")}</button>` : "")
    + `<button role="menuitem" data-do="move-new">${ic("plus")}${t("Move to new track")}</button>
       <button role="menuitem" data-do="listen">${ic(PJ.listen === c.id ? "pause" : "play")}${pjListenLabel(c)}</button>
       <button role="menuitem" data-do="clip-mute">${ic("wave")}${pjMuteLabel(c)}</button>`
    + `<button role="menuitem" data-do="cut-here">${ic("wave")}${t("Split clip here")}</button>`
    + (pjMergeIds(c).length ? `<button role="menuitem" data-do="merge-audio">${ic("plus")}${pjMergeLabel()}</button>` : "");
}
function pjRemoveTakeButton(c, index, active) {
  if (c.takes.length < 2 || !pjCanEditTakes(c)) return "";
  const label = active ? t("Remove Take {n} and switch to another take", {n: index + 1})
    : t("Remove Take {n} from this clip", {n: index + 1});
  return `<button class="ib sm pj-take-remove" title="${esc(label)}" aria-label="${esc(label)}"
    onclick="pjEditAudio('remove-take', {take: ${q(c.takes[index])}})">${ic("trash")}</button>`;
}
function pjTakeHeading(c) {
  const undo = PJ.lastAudioEdit;
  const removed = undo?.action === "remove-take" && undo.clip === c.id && undo.revision === PJ.p.edit_revision;
  return `<div class="pj-take-heading"><h3>${t("Takes")}</h3>
    ${removed ? `<button class="link pj-take-undo" onclick="pjEditAudio('undo')">${t("Undo removal")}</button>` : ""}</div>`;
}
function pjEditControls(c) {
  if (!pjCanEditAudio(c)) return "";
  return `<div class="isec"><div class="inline" style="flex-wrap:wrap">
    ${pjHasStems(c) ? `<button class="btn" onclick="pjEditAudio('solo-stems')">${t("Solo separated tracks")}</button>` : ""}
    <button class="btn" onclick="pjEditAudio('split')">${t("Split at playhead")}</button>
    ${pjMergeIds(c).length ? `<button class="btn" onclick="pjEditAudio('merge')">${pjMergeLabel()}</button>` : ""}
    </div><div class="small">${t("{key}-click more clips on this track to merge them.", {key: MAC ? "⌘" : "Ctrl"})}</div></div>`;
}
async function pjEditAudio(action, options = {}, c = pjClip(PJ.sel)) {
  const {at = pjShown() ? PJ.t : AB.t, take} = options;
  const chapter = !pjShown();
  const pid = PJ.id, undoing = action === "undo";
  if (undoing) {
    if (!pjUndoAvailable()) return;
    c = pjClip(PJ.lastAudioEdit.clip);
  }
  if (!c) return;
  const removing = action === "remove-take";
  const takeEdit = removing || (action === "undo" && PJ.lastAudioEdit?.action === "remove-take");
  if (PJ.editingAudio || !(takeEdit ? pjCanEditTakes(c) : pjCanEditAudio(c))) return;
  if (removing && (!c.takes.includes(take) || c.takes.length < 2)) return;
  if (PJ.busy || pjJobHere() || pjUnsavedText()) return toast(t("Wait for the current edit to finish."));
  if (action === "split" && !(at > pjStart(c) && at < pjStart(c) + pjDur(c))) return toast(t("Place the playhead inside the clip."));
  const clips = action === "merge" ? pjMergeIds(c) : [c.id];
  if (!clips.length || clips.some(pjClipBusy)) return toast(t("Wait for the current edit to finish."));
  const body = {...options, revision: PJ.p.edit_revision, clips};
  if (action === "split") body.at = at;
  if (undoing) body.token = PJ.lastAudioEdit.token;
  const edit = undoing ? PJ.lastAudioEdit.action : action;
  const placement = edit === "move" || edit === "unstack";
  const keepTime = placement || edit === "clip-mute" || edit === "clip-gain";
  const resume = (keepTime || edit === "solo-stems") && PJ.playing && !PJ.listen;
  PJ.editingAudio = true;
  if (chapter && !PJ.listen) abMusicStop();
  pjPause(); pjAuditionStop();
  try {
    const r = await pjApi("POST", pjUrl("/audio/" + action), body);
    if (PJ.id !== pid) return;
    PJ.sel = r.clip; PJ.extraClips = [];
    pjRememberEdit(action, r, pid);
    await pjLoad();
    if (PJ.id !== pid || PJ.sel !== r.clip || !pjClip(r.clip) || (chapter ? !abPj() : !pjShown())) return;
    const updated = pjClip(r.clip);
    const within = PJ.t >= pjStart(updated) && PJ.t < pjStart(updated) + pjDur(updated);
    if (chapter) {
      if (!keepTime && !takeEdit) abSeekClip(pjStart(updated));
    } else {
      pjSeek(keepTime || takeEdit || (edit === "solo-stems" && within) ? PJ.t : pjStart(updated));
      if (resume) pjPlay(PJ.t);
    }
    if (!keepTime) pjShowInsp();
    if (placement) requestAnimationFrame(() => {
      if (PJ.id === pid && PJ.sel === r.clip) $(chapter ? "abbody" : "pjtl").querySelector(`.pj-clip[data-cid="${CSS.escape(r.clip)}"]`)
        ?.scrollIntoView({block: "nearest", inline: "nearest"});
    });
    if (takeEdit) {
      if (removing && take === pjTake(c)) toast(t("Take removed. Now using Take {n}.", {n: updated.chosen + 1}));
      else toast(removing ? t("Take removed from this clip.") : t("Take restored."));
      const focus = removing ? ".pj-take-undo" : ".pj-take.on .ib";
      $("insp").querySelector(focus)?.focus({preventScroll: true});
    }
  } catch (err) {
    if (PJ.id === pid) { toast(ts(err.message), 5000); await pjLoad(); }
  } finally { PJ.editingAudio = false; }
}

// Keep only an unbroken chain of revision-matched edits for this project.
const pjUndoAvailable = () => !!PJ.lastAudioEdit && PJ.lastAudioEdit.pid === PJ.id &&
  PJ.lastAudioEdit.revision === PJ.p?.edit_revision;
function pjRememberEdit(action, result, pid) {
  const previous = pjUndoAvailable() ? PJ.lastAudioEdit : null;
  if (action === "undo") {
    PJ.lastAudioEdit = previous?.prior || null;
    if (PJ.lastAudioEdit) PJ.lastAudioEdit.revision = result.revision;
    return;
  }
  PJ.lastAudioEdit = result.undo ? {pid, action, clip: result.clip, revision: result.revision,
    token: result.undo, prior: previous} : null;
  let tail = PJ.lastAudioEdit;
  for (let i = 1; i < 12 && tail; i++) tail = tail.prior;
  if (tail) tail.prior = null;
}
function pjUndoName(action) {
  switch (action) {
    case "move": return t("Undo move");
    case "unstack": return t("Undo unstack");
    case "clip-mute": return t("Undo clip mute change");
    case "clip-gain": return t("Undo clip level");
    case "remove-take": return t("Undo removal");
    case "solo-stems": return t("Undo solo");
    case "split": return t("Undo split");
    default: return t("Undo merge");
  }
}
function pjMoveClip(cid, track, start_s) {
  const c = pjClip(cid);
  if (!pjCanEditAudio(c) || (track === c.track && start_s === undefined)) return;
  return pjEditAudio("move", {track, start_s}, c);
}
function pjUnstack(tid) {
  const tr = pjTracks().find(x => x.id === tid);
  if (!tr || tr.clips.some(pjClipBusy)) return toast(t("Wait for the current edit to finish."));
  const c = pjClip(tr.clips.includes(PJ.sel) ? PJ.sel : tr.clips[0]);
  return pjEditAudio("unstack", {}, c);
}
function pjMuteClip(c) {
  if (c) return pjEditAudio("clip-mute", {mute: !c.mute}, c);
}
const pjListenLabel = c => PJ.listen === c.id ? t("End preview") : t("Listen alone");
const pjMuteLabel = c => c.mute ? t("Unmute clip") : t("Mute clip");

function pjClipBar() {
  const bar = $(pjShown() ? "pjclipbar" : "abclipbar"), c = pjClip(PJ.sel);
  if (!bar) return;
  if (!pjShown() && !abPj()) { bar.hidden = true; return; }
  const show = pjCanEditAudio(c) && !PJ.extraClips?.length;
  const undo = pjUndoAvailable() && PJ.lastAudioEdit.action !== "remove-take";
  bar.hidden = !show && !undo;
  if (bar.hidden) return;
  const destinations = pjTracks().filter(tr => tr.id !== c?.track && tr.layout === "anchored" && !tr.hidden && !pjLocked(tr));
  const buttons = show ? `
    <strong title="${esc(c.name)}">${esc(c.name)}</strong>
    <button class="btn" data-op="mute" aria-pressed="${!!c.mute}">${pjMuteLabel(c)}</button>
    <button class="btn" data-op="listen" aria-pressed="${PJ.listen === c.id}" title="${t("Preview only. The exported mix stays the same.")}">${ic(PJ.listen === c.id ? "pause" : "play")}${pjListenLabel(c)}</button>
    <button class="btn" data-op="new">${ic("plus")}${t("Move to new track")}</button>
    ${destinations.length ? `<select aria-label="${t("Move to track")}"><option disabled selected value="">${t("Move to…")}</option>
      ${destinations.map(tr => `<option value="${esc(tr.id)}">${esc(pjChoiceName(destinations, tr))}</option>`).join("")}</select>` : ""}` : "";
  setHtml(bar, buttons + (undo ? `<button class="link" data-op="undo" aria-keyshortcuts="Meta+Z Control+Z">${pjUndoName(PJ.lastAudioEdit.action)}</button>` : ""));
}
function pjClipAction(e) {
  const c = pjClip(PJ.sel);
  switch (e.target.closest("button")?.dataset.op) {
    case "new": return pjMoveClip(PJ.sel, null);
    case "mute": return pjMuteClip(c);
    case "listen": return pjListen(c);
    case "undo": return pjEditAudio("undo");
  }
}
function pjChangeLane(e) {
  const track = e.target.value;
  e.target.selectedIndex = 0;
  if (track) pjMoveClip(PJ.sel, track);
}
for (const id of ["pjclipbar", "abclipbar"]) {
  $(id).addEventListener("click", pjClipAction);
  $(id).addEventListener("change", pjChangeLane);
}
