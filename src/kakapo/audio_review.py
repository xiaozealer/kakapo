"""Evidence for reviewing individual speech takes. Nothing in this module loads models or writes audio.

Only hard signal faults can request an unattended retry. Recognition, emotion and
voice estimates are fallible, especially for short dialogue, accents and screams.
An unavailable check is explicitly reported. A pass applies to the checks run.
"""

from __future__ import annotations

import math
import re
from difflib import SequenceMatcher

from kakapo.spoken_words import review_tokens as tokens


def measure(path):
    """Scan bounded blocks of the original channels. Downmixing can hide saturation or cancel speech."""
    import numpy as np
    import soundfile as sf

    peak = power = 0.0
    quiet = leading = longest = longest_at = frames = rails = 0
    first_clip = None
    with sf.SoundFile(path) as audio:
        sr = audio.samplerate
        hop = max(1, round(sr * 0.02))
        channels = audio.channels
        for block in audio.blocks(blocksize=hop * 100, dtype="float32", always_2d=True):
            if not np.isfinite(block).all():
                return {"fault": "nonfinite", "at_s": frames / sr}
            power += float(np.sum(np.square(block, dtype=np.float64)))
            peak = max(peak, float(np.max(np.abs(block))))
            at_rail = np.any(np.abs(block) >= 32767 / 32768, axis=1)
            rails += int(at_rail.sum())
            if first_clip is None and at_rail.any():
                first_clip = (frames + int(at_rail.argmax())) / sr
            for i in range(0, len(block), hop):
                part = block[i : i + hop]
                if np.max(np.abs(part)) < 0.001:
                    if leading == frames:
                        leading += len(part)
                    quiet += len(part)
                else:
                    if quiet > longest and quiet < frames:
                        longest, longest_at = quiet, frames - quiet
                    quiet = 0
                frames += len(part)
    if not frames or peak < 1e-5:
        return {"fault": "silent", "seconds": frames / sr}
    return dict(
        seconds=frames / sr,
        peak_db=20 * math.log10(peak),
        rms_db=10 * math.log10(power / (frames * channels)),
        clipped_frames=rails,
        first_clip_s=first_clip,
        leading_s=leading / sr,
        trailing_s=quiet / sr,
        internal_gap_s=longest / sr,
        gap_at_s=longest_at / sr,
    )


def differences(text, heard):
    a, b = tokens(text), tokens(heard)
    return [{"kind": op, "expected": a[i:j], "heard": b[k:l], "index": i} for op, i, j, k, l in SequenceMatcher(None, a, b, autojunk=False).get_opcodes() if op != "equal"]


def speaker_issue(similarity, alternative=None):
    """A competing chapter voice is evidence for a listen, never grounds for recasting."""
    if similarity is None:
        return None
    if alternative is not None and alternative >= 0.3 and alternative - similarity >= 0.05:
        return "cast"
    if similarity < 0.3:
        return "voice"
    return None


def _english_cardinal(heard):
    """Recognizers may spell one spoken count as digits. Leave codes, amounts, dates and signs for review."""
    matches = list(re.finditer(r"\d+", heard))
    if len(matches) != 1 or not re.fullmatch(r"0|[1-9][0-9]?", matches[0].group()):
        return None
    match = matches[0]
    # A detached sign or unit can still belong to the digits after Unicode normalization.
    if match.group() not in tokens(heard):
        return None
    left, right = heard[: match.start()], heard[match.end() :]
    if (left and not left[-1].isspace()) or (right and right[0] not in " .,!?;:\n"):
        return None
    if re.search(r"[+\-−$/%£€¥#]$", left.rstrip()) or re.match(r"[%/]", right.lstrip()):
        return None
    small = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
    n = int(match.group())
    if n < 20:
        spelled = [small[n]]
    else:
        spelled = ["twenty thirty forty fifty sixty seventy eighty ninety".split()[n // 10 - 2]]
        if n % 10:
            spelled.append(small[n % 10])
    return tokens(left) + spelled + tokens(right)


def _transcript_check(text, heard, words, language, references):
    """Keep spelling differences for inspection. Flag only differences the listener could hear."""

    def spoken(s):
        # Spoken Mandarin does not distinguish these three written pronouns.
        return ["他" if language == "zh" and t in {"她", "它"} else t for t in tokens(s)]

    expected = spoken(text)
    observed = spoken(heard)
    if expected == observed or (language == "en" and expected == _english_cardinal(heard)):
        return None
    clips = (spoken(s) for s in references if s)
    if any(len(ref) >= 4 and observed[: len(ref)] == ref and expected[: len(ref)] != ref for ref in clips):
        kind, action, index = "reference_audio", "Check whether the voice reference was spoken in place of the script or before it.", 0
    elif len(expected) >= 2 and observed == expected + expected:
        kind, action, index = "repeated_line", "Listen for a second reading of the whole line.", len(expected)
    else:
        index = next((i for i, (x, y) in enumerate(zip(expected, observed)) if x != y), min(len(expected), len(observed)))
        kind, action = "words", "Listen at the mismatch and check pronunciation before changing the script."

    # Only seek when the aligner's tokens agree with the transcript, including
    # Chinese words split into several Han characters or a trailing deletion.
    times = [(token, start) for word, start, _ in words for token in spoken(word)]
    at = None
    if times and [t for t, _ in times] == observed:
        at = times[min(index, len(times) - 1)][1]
    return dict(code=kind, action=action, at=at)


def review(
    signal,
    text,
    *,
    heard=None,
    words=(),
    language=None,
    reference_text=None,
    other_reference_texts=(),
    target_s=None,
    mood=None,
    scores=None,
    baseline=None,
    similarity=None,
    alternative=None,
    previous_db=None,
    observation=None,
    max_gap_s=1.2,
    pace_reference=None,
):
    """Review a single line. Pass previous_db only within a continuous passage by one speaker in the same style."""
    issues = []
    coverage = ["signal"]

    def issue(code, action, *, at=None, retry=False):
        issues.append(dict(code=code, action=action, at_s=at, retry=retry))

    fault = signal.get("fault")
    if fault:
        issue(fault, "Render a fresh take with the same voice and words.", retry=True)
    else:
        if signal["clipped_frames"] >= 3:
            issue(
                "saturation", "Check for distortion. Reduce the synthesis level if the signal is overloaded.", at=signal["first_clip_s"], retry=signal["peak_db"] > 0 or signal["clipped_frames"] >= 32
            )
        if signal["internal_gap_s"] > max_gap_s:
            issue("pause", "Check the silence against the script. Shorten only unintended gaps.", at=signal["gap_at_s"])
        if target_s is not None and signal["seconds"] > target_s + 0.05:
            issue("overrun", "Shorten the translation or extend the available time.", at=target_s)
        if previous_db is not None:
            coverage.append("continuity")
            if abs(signal["rms_db"] - previous_db) > 10:
                issue("level_jump", "Compare with the preceding line before matching levels.")
    changes = None
    spelling_only = False
    if heard is not None:
        coverage.append("transcript")
        changes = differences(text, heard)
        if changes:
            finding = _transcript_check(text, heard, words, language, (reference_text, *other_reference_texts))
            if finding:
                if finding["code"] == "repeated_line" and finding["at"] is None and signal.get("internal_gap_s", 0) >= 0.2:
                    # An exact duplicate with no word times can be auditioned at
                    # the pause between readings. Never guess a word boundary.
                    mid = signal["gap_at_s"] + signal["internal_gap_s"] / 2
                    if abs(mid - signal["seconds"] / 2) <= signal["seconds"] * 0.08:
                        finding["at"] = signal["gap_at_s"]
                issue(**finding)
            else:
                spelling_only = True
    # The user-selected reference must be the same line at the intended pace.
    # Exclude edge silence and do not count missing words as a faster reading.
    if pace_reference and not fault and not pace_reference.get("fault") and changes == []:

        def spoken(s):
            return s["seconds"] - s["leading_s"] - s["trailing_s"]

        coverage.append("pace_reference")
        if spoken(pace_reference) >= 1 and 0 < spoken(signal) < 0.7 * spoken(pace_reference):
            issue("rushed", "This reading is much shorter than the reference. Compare the pace before replacing it.", at=signal["leading_s"])
    if words:
        coverage.append("timing")
        window = words[-1][2] - words[0][1]
        if not any(row["code"] == "rushed" for row in issues) and len(words) >= 5 and window > 0 and len(words) / window > (7 if re.search(r"[\u3400-\u9fff]", text) else 4.5):
            issue("rushed", "Try a slower reading, keeping the same emotion.", at=words[0][1])
    if similarity is not None:
        coverage.append("speaker")
        if alternative is not None:
            coverage.append("cast")
        finding = speaker_issue(similarity, alternative)
        if finding == "cast":
            issue("cast", "Listen for a possible switch to another voice in this chapter.")
        elif finding == "voice":
            issue("voice", "Compare with a longer reference in the same style. A shout or whisper can change the score.")
    if scores and mood in scores:
        coverage.append("emotion")
        strongest = max(scores, key=scores.get)
        if strongest != mood and scores[strongest] >= 0.7 and scores[mood] < 0.15 and scores[strongest] - (baseline or {}).get(strongest, 0) >= 0.2:
            issue("delivery", f"Listen for {mood}. The emotion model leaned toward {strongest}.")
    if observation:
        coverage.append("listening_note")
    status = "retry" if any(x["retry"] for x in issues) else "check" if issues else "pass" if heard is not None else "partial"
    return dict(status=status, checked=coverage, issues=issues, differences=changes, spelling_only=spelling_only, observation=observation)


def correct(lines, assess, render, *, limit=1, cancelled=lambda: False):
    """Bounded opt-in retries. render receives the original line, targeted findings and attempt number.

    It must write a fresh candidate. Only a fully checked replacement can displace the
    original. A caller decides whether to publish the returned selection.
    """
    if limit not in (0, 1, 2):
        raise ValueError("Choose zero, one or two retries")
    selected = []
    for line in lines:
        if cancelled():
            break
        original = line["path"]
        result = assess(line, original)
        history = [(original, result)]
        chosen = original
        for n in range(1, limit + 1):
            if result["status"] != "retry" or cancelled():
                break
            path = render(dict(line), result["issues"], n)
            if any(path == previous for previous, _ in history):
                raise ValueError("A retry must have a new file")
            if cancelled():
                break
            result = assess(line, path)
            history.append((path, result))
            if result["status"] == "pass" and set(history[0][1]["checked"]) <= set(result["checked"]):
                chosen = path
        selected.append(dict(id=line["id"], chosen=chosen, history=history))
    return selected
