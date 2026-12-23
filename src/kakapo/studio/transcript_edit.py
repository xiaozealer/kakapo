"""Preview reversible transcript cuts in the original take's time coordinates."""

import math
from copy import deepcopy

from kakapo.spoken_words import SPOKEN_UNIT, tokens


def require_untrimmed(clip):
    if clip.trim.get("start_s") or clip.trim.get("end_s") is not None or clip.trim.get("fade_out_s"):
        raise ValueError("Use the untrimmed take for this edit.")


def _segments(clip):
    transcript = clip.checks.get("transcript") or {}
    if not clip.take or transcript.get("take") != clip.take:
        raise ValueError("Transcribe the selected take first.")
    require_untrimmed(clip)
    rows = transcript.get("segments") or []
    if not isinstance(rows, list) or not rows:
        raise ValueError("Transcribe the selected take first.")
    last = 0
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("text"), str):
            raise ValueError("Transcribe the selected take first.")
        key = row.get("id")
        if not isinstance(key, str) or not key or key in seen:
            raise ValueError("Transcribe the take with unique segment IDs first.")
        seen.add(key)
        if not _timed(row) or row["start"] < last:
            raise ValueError("The transcript needs ordered, finite timestamps.")
        last = row["start"]
        words = row.get("words") or []
        if not isinstance(words, list) or any(not isinstance(w, dict) or not isinstance(w.get("text"), str) or not _timed(w, word=True) for w in words):
            raise ValueError("Word alignment is uncertain.")
    return rows


def can_cut(clip):
    """Use the same take and timing requirements for suggestions as for the editor."""
    try:
        _segments(clip)
    except ValueError:
        return False
    return True


def _timed(row, *, word=False):
    # ASR can place two short words on the same frame. Preserve point markers,
    # but never use them as evidence for cutting inside a sentence.
    a, b = row.get("start"), row.get("end")
    return type(a) in (float, int) and type(b) in (float, int) and 0 <= a <= b < math.inf and (word or a < b)


def keep_through(clip, segment_id, *, fade_s=0.03):
    """Cut in the next pause, leaving both speech and the original take untouched."""
    segments = _segments(clip)
    matches = [i for i, segment in enumerate(segments) if segment.get("id") == segment_id]
    if len(matches) != 1 or matches[0] + 1 >= len(segments):
        raise ValueError("Choose the last sentence to keep, before the end of the recording.")
    cut = matches[0] + 1
    end = max(float(s["end"]) for s in segments[:cut])
    start = min(float(s["start"]) for s in segments[cut:])
    if not (0 < end < start < math.inf and 0 < fade_s <= 0.1 and start - end >= 2 * fade_s + 0.04):
        raise ValueError("No clear pause at this boundary. Adjust the cut manually.")
    return dict(
        take=clip.take,
        clip=clip.id,
        kept=[s["text"] for s in segments[:cut]],
        removed=[s["text"] for s in segments[cut:]],
        before=dict(clip.trim),
        after=dict(start_s=0.0, end_s=(start + end) / 2, fade_out_s=fade_s),
    )


def _repeat_prefix(segment):
    """Recognize an interrupted restart. Never infer a cut from text alone."""
    words = segment.get("words") or []
    if any(w["start"] == w["end"] for w in words):
        return 0
    units = [tokens(w["text"]) for w in words]
    if [t for unit in units for t in unit] != tokens(segment["text"]):
        return 0
    for n in range(min(5, len(units) // 2), 1, -1):
        if all(units[:n]) and units[:n] == units[n : 2 * n] and words[n]["start"] - words[n - 1]["end"] >= 0.12:
            return n
    return 0


def suggestions(clip):
    """Hints for the editor. Only explicitly selected hints reach the splice plan."""
    segments = _segments(clip)
    result = []
    last = 0
    for i, row in enumerate(segments):
        if i and row["start"] - last > 1.5:
            result.append(dict(kind="pause", segment=row["id"], seconds=row["start"] - last))
        last = max(last, row["end"])
        words = tokens(row["text"])
        if i and i + 1 < len(segments):
            following = segments[i + 1]
            if words in (["um"], ["uh"], ["erm"], ["呃"]):
                result.append(dict(kind="filler", segment=row["id"]))
            elif len(words) > 1 and words == tokens(following["text"]) and row.get("speaker") == following.get("speaker"):
                result.append(dict(kind="duplicate", segment=row["id"]))
        if i and _repeat_prefix(row):
            result.append(dict(kind="restart", segment=row["id"]))
    return result


def _selection(values, available):
    if not isinstance(values, (list, tuple)) or not all(isinstance(v, str) for v in values) or len(set(values)) != len(values) or not set(values) <= available:
        raise ValueError("Choose existing transcript segments once each.")
    return set(values)


def boundary(a, b, from_left):
    if b - a < 0.10:
        raise ValueError("No clear pause at this boundary. Adjust the cut manually.")
    margin = min(0.16, (b - a) / 2)
    return a + margin if from_left else b - margin


def plan(clip, *, remove=(), restarts=(), pauses=()):
    """Preview interior removals, false starts and long pauses. No clip or audio mutation."""
    rows = _segments(clip)
    available = {r.get("id") for r in rows}
    remove, restarts, pauses = (_selection(group, available) for group in (remove, restarts, pauses))
    if not (remove | restarts | pauses) or (remove & restarts) or (remove & pauses) or (pauses & restarts):
        raise ValueError("Choose one edit per selected segment.")
    if rows[0]["id"] in remove | restarts | pauses or rows[-1]["id"] in remove:
        raise ValueError("Use trim for the start or end of a recording.")

    cuts, kept = [], []
    i, previous = 0, 0
    while i < len(rows):
        r = deepcopy(rows[i])
        key = r["id"]
        if key in remove:
            j = i + 1
            while j < len(rows) and rows[j]["id"] in remove:
                j += 1
            group = rows[i:j]
            a = boundary(previous, r["start"], True)
            b = boundary(max(s["end"] for s in group), rows[j]["start"], False)
            cuts.append(dict(kind="passage", start=a, end=b, segments=[s["id"] for s in group], text=" ".join(s["text"] for s in group)))
            i = j
            continue
        if key in pauses:
            if r["start"] - previous <= 1.5:
                raise ValueError("Choose a gap longer than 1.5 seconds.")
            cuts.append(dict(kind="pause", start=previous + 0.26, end=r["start"] - 0.26, segments=[key], text=""))
        if key in restarts:
            n = _repeat_prefix(r)
            if not n:
                raise ValueError("This segment has no isolated repeated opening.")
            words = r["words"]
            cursor = r["start"]
            for word in words:
                if not cursor <= word["start"] < word["end"] <= r["end"]:
                    raise ValueError("Word alignment is uncertain.")
                cursor = word["end"]
            a = boundary(previous, r["start"], True)
            b = boundary(words[n - 1]["end"], words[n]["start"], False)
            cuts.append(dict(kind="restart", start=a, end=b, segments=[key], text=" ".join(w["text"] for w in words[:n])))
            r.update(start=words[n]["start"], words=words[n:])
            # Keep punctuation, case and spacing in the remainder of the source clause.
            matches = list(SPOKEN_UNIT.finditer(r["text"]))
            first = sum(len(tokens(w["text"])) for w in words[:n])
            if len(matches) != len(tokens(r["text"])):
                raise ValueError("Cannot locate the restart in the manuscript.")
            r["text"] = r["text"][matches[first].start() :]
        previous = max(previous, r["end"])
        kept.append(r)
        i += 1
    if any(c["start"] >= c["end"] for c in cuts) or any(a["end"] >= b["start"] for a, b in zip(cuts, cuts[1:])):
        raise ValueError("These edits overlap. Choose one cut at this boundary.")
    # Studio does not judge which words carry meaning. A pause or a restart removes nothing that is
    # not said again; a segment the hints show as a filler or a repeat of the next one is redundant by
    # structure. Every other removed passage asks for the listener's check before it is saved.
    redundant = {h["segment"] for h in suggestions(clip) if h["kind"] in ("filler", "duplicate")}
    for cut in cuts:
        cut["attention"] = cut["kind"] == "passage" and not set(cut["segments"]) <= redundant
    return dict(take=clip.take, clip=clip.id, cuts=cuts, kept=kept)


def source_map(preview, rate, total):
    """Half-open frame intervals. Every retained frame has one original source position."""
    result, start, dest = [], 0, 0
    for cut in preview["cuts"]:
        end, resume = round(cut["start"] * rate), round(cut["end"] * rate)
        if not start < end < resume < total:
            raise ValueError("Cut outside the source recording.")
        result.append(dict(start=start, end=end, dest=dest))
        dest += end - start
        start = resume
    result.append(dict(start=start, end=total, dest=dest))
    return result


def remap(preview, spans, rate):
    """Retain speaker labels and word times, with each cut on the same sample as its audio."""
    rows = deepcopy(preview["kept"])
    index = 0
    for row in rows:
        while index + 1 < len(spans) and spans[index]["end"] <= round(row["start"] * rate):
            index += 1
        span = spans[index]
        for part in [row, *(row.get("words") or [])]:
            if not span["start"] <= round(part["start"] * rate) <= round(part["end"] * rate) <= span["end"]:
                raise ValueError("This cut would cross retained speech.")
            for key in ("start", "end"):
                part[key] = (round(part[key] * rate) - span["start"] + span["dest"]) / rate
    return rows


def blocks(read, spans, rate, start=0, stop=None):
    """Stream a whole edit or the exact same join for a short audition. Positions are output frames."""
    import numpy as np

    n = round(rate * 0.012)
    ramp = np.sin(np.linspace(0, math.pi / 2, n)) ** 2
    for i, span in enumerate(spans):
        length = span["end"] - span["start"]
        if n < 2 or length < n * ((i > 0) + (i + 1 < len(spans))):
            raise ValueError("No room to smooth this cut.")
        a = max(0, start - span["dest"])
        b = min(length, stop - span["dest"]) if stop is not None else length
        for pos in range(a, b, 65536):
            end = min(pos + 65536, b)
            chunk = read(span["start"] + pos, end - pos)
            if len(chunk) != end - pos:
                raise ValueError("The recording ended unexpectedly.")
            fade = ramp[:, None] if chunk.ndim == 2 else ramp
            if i and pos < n:
                chunk[: n - pos] *= fade[pos:end]
            if i + 1 < len(spans) and end > length - n:
                offset = max(pos, length - n)
                chunk[offset - pos :] *= fade[length - end : length - offset][::-1]
            yield chunk


def splice(samples, spans, rate):
    import numpy as np

    return np.concatenate(list(blocks(lambda offset, count: samples[offset : offset + count].copy(), spans, rate)))
