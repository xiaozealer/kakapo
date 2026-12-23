"""Route generated backing into available lanes on the private audition copy."""

from __future__ import annotations

from kakapo.project.model import Project, Track
from kakapo.project.store import LOCKED, hidden


def empty(project: Project, kind: str, layer: str) -> Track | None:
    """Prefer dedicated lanes, then neutral ones. Never change an existing fader or routing."""
    fallback = None
    for track in project.tracks:
        if (track.kind != kind or track.layout != "anchored" or track.clips or track.gain_db
                or track.mute or track.solo or hidden(track) or track.extra.get(LOCKED) or track.extra.get("approved")):
            continue
        role = track.extra.get("layer")
        if role == layer:
            return track
        if not role and fallback is None:
            fallback = track
    return fallback


def route(project: Project, source: Track) -> Track:
    """Move a newly rendered stem only. Keep the original lane's name, order and ownership."""
    layer = source.extra.get("layer") or source.kind
    dest = empty(project, source.kind, layer)
    if not dest:
        return source
    for cid in source.clips:
        clip = project.clip(cid)
        clip.track = dest.id
        # A generic Sounds track can be reused for a different role after the
        # last clip is removed. Don't permanently tag it as assistant-owned.
        clip.extra["layer"] = layer
        dest.clips.append(cid)
    project.tracks.remove(source)
    return dest


def route_generated(before: Project, draft: Project, plan):
    """Only auto-placed music and effects. Run after checking the plugin's isolated outputs."""
    if not any(step["op"] in {"music/1", "sfx/1"} for step in plan) or any(
            step.get("args", {}).get("track") for step in plan):
        return
    known = {track.id for track in before.tracks}
    for track in list(draft.tracks):
        if (track.id not in known and track.kind in {"music", "effects"} and track.clips
                and all(draft.clip(cid).kind in {"music", "effect"} for cid in track.clips)):
            route(draft, track)
