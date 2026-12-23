"""The voice bank and the reference-clip choice, shared by every speech engine.

Voice bank (clone/bank/bank.json plus voices added in the studio, studio/custom/voices.json): per voice, clean 4-10 s
reference clips with transcript, mood label, recording quality and how typical the clip is of the voice (own_sim).
A zero-shot engine copies the clip it is given, so which clip is used matters as much as the engine: pick_ref() takes the
probe winner when there is one (tools/probe_refs.py), else the cleanest 5-9 s clip among the clips at least as typical of
the voice as its median clip.

Voices added in the studio live in the active bank's folder (tts/banks.py; studio/custom for the default bank): voices.json
({voice: [clip]}, same clip format as the bank), their clips under voices/<voice>/, and voice_cards.json (cards of
uploaded voices, so automatic casting can choose them). The file is re-read before every change, so the studio and a
`kakapo addvoice` process never overwrite each other's voices.

A workspace can hold several banks; one is in use at a time (use_bank). Only the default bank offers the audiobook's
voices; any voice can be removed from a bank: one added in the studio is deleted with its clips, an audiobook voice is
hidden from that bank and can be restored. A voice that is deleted takes with it what was generated from its clips: the
audio cache keeps a list of which clip each cached file was made from (remember, forget_clips). Narration is read by the voice named NARRATOR, or in a bank without one by the
voice chosen as its narrator (narrator()).
"""
import hashlib
import os
import re
import shutil

import soundfile as sf

from kakapo import config
from kakapo.storage import read_json, write_json
from kakapo.tts import banks
from kakapo.tts.clip_index import ClipIndex

ASCII_MARKS = str.maketrans({"，": ",", "。": ".", "？": "?", "！": "!", "：": ":", "；": ";"})


def tidy(text):
    """A sentence in Latin letters (an English speaker: the Mandarin recogniser writes the words, with Chinese marks) gets
    the marks English uses; Chinese text is left as it is."""
    if re.search(r"[一-鿿]", text) or not re.search(r"[A-Za-z]", text):
        return text
    text = re.sub(r"\s+([,.?!:;])", r"\1", text.translate(ASCII_MARKS))
    return re.sub(r"([,.?!:;])(?=[A-Za-z])", r"\1 ", text).strip()  # a Chinese mark carries its own space; an English one needs one


def portable(path, root):
    """A clip's path as it is kept: relative to the workspace when it lies inside it. Clips added before paths were kept
    this way hold absolute paths; one that points into another workspace (a copied or moved workspace) is found again at
    the same place under studio/ in this one."""
    if not os.path.isabs(path):
        return path
    rel = os.path.relpath(path, root)
    if not rel.startswith(".."):
        return rel
    k = path.rfind(os.sep + "studio" + os.sep)
    if k >= 0 and os.path.exists(os.path.join(root, path[k + 1:])):
        return path[k + 1:]
    return path


class VoiceBank:
    def __init__(self, workspace=None, bank=None):
        """bank: the bank to use (default: the workspace's active one, banks.active)."""
        self.root = str(workspace or config.workspace())
        self.cache = os.path.join(self.root, "studio/cache")  # generated audio, keyed by text + clip + settings
        os.makedirs(self.cache, exist_ok=True)
        self._clips = ClipIndex(self.root, self.cache)
        self.bank, self.custom_voices, self.built_voices, self.hidden, self.meta = {}, {}, set(), [], {}
        self.use_bank(bank or banks.active(self.root))

    # ---------------- bank
    def use_bank(self, name):
        """Switch to another bank of the workspace (it stays the object's bank; banks.set_active makes it the workspace's)."""
        if name not in banks.names(self.root):
            raise ValueError(f"no voice bank named {name!r}")
        self.bank_name = name
        self.custom = banks.folder(self.root, name)  # this bank's own voices, cards and cast map
        os.makedirs(self.custom, exist_ok=True)
        self.custom_cards = os.path.join(self.custom, "voice_cards.json")  # cards of uploaded voices (casting)
        self.cast_map = os.path.join(self.custom, "cast_map.json")  # character of a new text -> voice, kept across chapters
        # how the narrator says names that are written differently (tts/lexicon.py)
        self.lexicon_path = os.path.join(self.root, "studio/lexicon.json") if name == banks.DEFAULT else os.path.join(self.custom, "lexicon.json")
        self.load_bank()

    def load_bank(self):
        self.meta, built, self.custom_voices = banks.read_clips(self.root, self.bank_name)
        self.built_voices = set(built)  # the voices found in the audiobook (`kakapo bank`), hidden ones included
        self.hidden = [v for v in self.meta["removed"] if v in built]
        for refs in self.custom_voices.values():
            for r in refs:  # a clip kept with an absolute path into another workspace (this one was copied or moved)
                if os.path.isabs(r["audio"]) and os.path.relpath(r["audio"], self.root).startswith(".."):
                    r["audio"] = portable(r["audio"], self.root)
                if r.get("text"):  # English clips added before their marks were made English
                    r["text"] = tidy(r["text"])
        self.bank, self.removed_clips = banks.visible_clips(self.meta, built, self.custom_voices)

    def card_files(self):
        """The voice-card files that apply to this bank (script.read_cards): the audiobook's when it is offered, and the bank's own."""
        return ([os.path.join(self.root, "clone/bank/voice_cards.json")] if self.meta["audiobook"] else []) + [self.custom_cards]

    def aliases(self):
        """What the source's characters are also called ({alias: character}), so a new text's speakers are recognised:
        from `kakapo tag` for the audiobook's bank, aliases.json for a bank built from another audiobook."""
        if self.bank_name == banks.DEFAULT:
            return read_json(os.path.join(self.root, "outputs/asr_tags_merge.json"), {}).get("alias_to_canonical", {}) if self.meta["audiobook"] else {}
        return read_json(os.path.join(self.custom, "aliases.json"), {})

    def narrator(self):
        """The voice that reads narration: NARRATOR when the bank has it, else the one chosen for this bank, else its first
        voice; None for an empty bank."""
        if "NARRATOR" in self.bank:
            return "NARRATOR"
        return self.meta.get("narrator") if self.meta.get("narrator") in self.bank else next(iter(self.bank), None)

    def set_narrator(self, name):
        if name not in self.bank:
            raise ValueError(f"no voice named {name!r} in this bank")
        banks.write_meta(self.root, self.bank_name, {**banks.read_meta(self.root, self.bank_name), "narrator": name})
        self.load_bank()

    def set_standing(self, voice, ref_id):
        """Make one of a voice's clips the one its lines are spoken from (None: back to the automatic choice). Kept with the bank."""
        if voice not in self.bank:
            raise ValueError(f"no voice named {voice!r} in this bank")
        if ref_id is not None and ref_id not in {r["id"] for r in self.bank[voice]}:
            raise ValueError(f"{voice!r} has no clip {ref_id!r}")
        meta = banks.read_meta(self.root, self.bank_name)
        standing = {k: v for k, v in (meta.get("standing") or {}).items() if k != voice}
        if ref_id is not None:
            standing[voice] = ref_id
        banks.write_meta(self.root, self.bank_name, {**meta, "standing": standing})
        self.load_bank()

    # ---------------- the voices of a model that speaks in its own (a preset-voice model: [op.voice] presets)
    GENDER = {"男": "male", "女": "female", "male": "male", "female": "female"}

    def presets(self, model, choices, default="", lang=None):
        """{voice: preset id} for every voice of the bank, as a model that speaks in its own voices says them: the one
        chosen for a voice (set_preset, kept with the bank per model), else one given here. Given: the narrator first, then
        every other voice in the bank's order, the model's default voice if it is of the voice's gender (from its card) and
        not yet given, else the next of its gender not yet given, so no two sound the same while the model has enough. choices: the
        model's Presets; lang: only those of this language (when one is), as long as some are."""
        from kakapo import script

        pool = [c for c in choices if not lang or not c.lang or c.lang == lang] or list(choices)
        if not pool:
            return {}
        ids = {c.id for c in pool}
        kept = ((banks.read_meta(self.root, self.bank_name).get("presets") or {}).get(model) or {})
        cards = script.read_cards(self.card_files())
        gender = lambda v: self.GENDER.get(((cards.get(v) or {}).get("profile") or {}).get("gender") or "", "")
        narr = self.narrator()
        order = ([narr] if narr else []) + [v for v in self.bank if v != narr]
        out, used = {}, set()
        for v in order:
            if kept.get(v) in ids:
                out[v] = kept[v]
                used.add(kept[v])
        for v in order:
            if v in out:
                continue
            g = gender(v)
            fits = sorted((c.id for c in pool if not g or not c.gender or c.gender == g), key=lambda c: c != default)  # the default first
            pick = next((c for c in fits if c not in used), None) or next((c.id for c in pool if c.id not in used), None) or (fits or [pool[0].id])[0]
            out[v] = pick
            used.add(pick)
        return out

    def set_preset(self, model, voice, preset):
        """Choose which of a model's own voices a voice of the bank speaks in (None: back to the one given). Kept with
        the bank, per model."""
        if voice not in self.bank:
            raise ValueError(f"no voice named {voice!r} in this bank")
        meta = banks.read_meta(self.root, self.bank_name)
        allp = {k: dict(v) for k, v in (meta.get("presets") or {}).items()}
        mine = allp.setdefault(model, {})
        if preset is None:
            mine.pop(voice, None)
        else:
            mine[voice] = str(preset)
        banks.write_meta(self.root, self.bank_name, {**meta, "presets": {k: v for k, v in allp.items() if v}})
        self.load_bank()

    def remove_clip(self, voice, ref_id):
        """Take one clip out of a voice (a bad take, a noisy recording): it is no longer used, but kept so it can be
        restored (restore_clips). A voice keeps at least one clip; when it was the voice's default clip, the automatic
        choice takes over. Audio made from it stays in the cache, found again if it comes back."""
        if voice not in self.bank:
            raise ValueError(f"no voice named {voice!r} in this bank")
        if ref_id not in {r["id"] for r in self.bank[voice]}:
            raise ValueError(f"{voice!r} has no clip {ref_id!r}")
        if len(self.bank[voice]) <= 1:
            raise ValueError("a voice keeps at least one clip")
        meta = banks.read_meta(self.root, self.bank_name)
        gone = {**(meta.get("removed_clips") or {})}
        gone[voice] = sorted(set(gone.get(voice, [])) | {ref_id})
        standing = {k: v for k, v in (meta.get("standing") or {}).items() if not (k == voice and v == ref_id)}
        banks.write_meta(self.root, self.bank_name, {**meta, "removed_clips": gone, "standing": standing})
        self.load_bank()

    def restore_clips(self, voice, ids=None):
        """Bring back clips removed from a voice (ids; None: all of them). Returns the ids restored."""
        meta = banks.read_meta(self.root, self.bank_name)
        gone = {**(meta.get("removed_clips") or {})}
        had = gone.get(voice, [])
        back = [i for i in had if ids is None or i in ids]
        left = [i for i in had if i not in back]
        if left:
            gone[voice] = left
        else:
            gone.pop(voice, None)
        banks.write_meta(self.root, self.bank_name, {**meta, "removed_clips": gone})
        self.load_bank()
        return back

    def remove_voice(self, name):
        """Remove a voice from this bank: "deleted" (a voice added in the studio, with its clips), "hidden" (an audiobook
        voice: it can be restored), or None when the bank has no such voice."""
        added = name in read_json(os.path.join(self.custom, "voices.json"), {})
        if added:  # clips added in the studio are deleted; an audiobook voice they were added to is then hidden as well
            self.remove_custom_voice(name)
        if name in self.built_voices and name in self.bank:
            meta = banks.read_meta(self.root, self.bank_name)
            banks.write_meta(self.root, self.bank_name, {**meta, "removed": sorted(set(meta["removed"]) | {name})})
            self.load_bank()
            return "hidden"
        return "deleted" if added else None

    def restore_voices(self):
        """Bring back the audiobook voices hidden from this bank; returns their names."""
        back = list(self.hidden)
        banks.write_meta(self.root, self.bank_name, {**banks.read_meta(self.root, self.bank_name), "removed": []})
        self.load_bank()
        return back

    def voice_dir(self, name):
        """Where the clips of a voice added in the studio are kept."""
        return os.path.join(self.custom, "voices", banks.voice_folder(name))

    def _change_custom(self, change):
        """Apply change(voices) to studio/custom/voices.json as it is on disk now, save it and reload the bank."""
        path = os.path.join(self.custom, "voices.json")
        voices = read_json(path, {})
        change(voices)
        write_json(path, voices)
        self.load_bank()

    def add_custom_voice(self, name, audio_path, text):
        """Add a voice from one clip and its exact transcript (zero-shot: no training)."""
        ref = {"id": f"custom_{hashlib.sha1((name + text).encode()).hexdigest()[:8]}", "audio": audio_path, "text": text,
               "dur": round(sf.info(audio_path).duration, 2), "emotion": "neutral", "emotion_score": 0, "own_sim": 1.0, "custom": True}
        self._change_custom(lambda v: v.setdefault(name, []).append(ref))
        return ref

    def add_custom_clips(self, name, refs, card=None):
        """Add clips to a voice: a new voice, one added before, or a voice of the audiobook (the clips join its own; the
        audiobook's files are not changed). card: its voice card for automatic casting (casting/cards.py format). Clips with
        an id the voice already has replace the old ones."""
        ids = {r["id"] for r in refs}
        self._change_custom(lambda v: v.__setitem__(name, [r for r in v.get(name, []) if r["id"] not in ids] + [{**r, "custom": True} for r in refs]))
        if card is not None:
            cards = read_json(self.custom_cards, {})
            cards[name] = card
            write_json(self.custom_cards, cards)
        return self.custom_voices[name]

    def remember(self, name, *clips):
        """Associate a generated line and its variants with their input recordings."""
        self._clips.remember(name, clips)

    def forget_clips(self, clips):
        """Remove cached files and saved project takes derived from these recordings."""
        return self._clips.forget(clips)

    def remove_custom_voice(self, name):
        """Remove a voice added in the studio, its card, its clip files and what was generated from them
        (`self.forgotten`: how many cached files went). False when there is no such voice."""
        refs = read_json(os.path.join(self.custom, "voices.json"), {}).get(name)
        if refs is None:
            return False
        self.forgotten = self.forget_clips([r["audio"] for r in refs])
        self._change_custom(lambda v: v.pop(name, None))
        cards = read_json(self.custom_cards, {})
        if cards.pop(name, None) is not None:
            write_json(self.custom_cards, cards)
        mine = os.path.realpath(self.custom) + os.sep
        for r in refs:  # only files the studio made itself
            f = os.path.realpath(os.path.join(self.root, r["audio"]))
            if f.startswith(mine) and os.path.isfile(f):
                os.remove(f)
        d = self.voice_dir(name)
        if os.path.isdir(d) and not os.listdir(d):
            shutil.rmtree(d)
        return True

    def voices(self):
        return list(self.bank)

    def find_ref(self, ref_id):
        for refs in self.bank.values():
            for r in refs:
                if r["id"] == ref_id:
                    return r
        return None

    # ---------------- which clip
    def mood_ref(self, voice, mood):
        """The voice's clip to speak a line of `mood` from, or None when it has no clip of that mood (or the mood is
        neutral or unknown): a speech model copies its reference's delivery, so an angry line is nearer angry from an
        angry clip of the voice than from its calm standing clip with "angry" in words."""
        refs = self.bank.get(voice) or []
        if mood in (None, "", "auto", "neutral") or not any(r.get("emotion") == mood for r in refs):
            return None
        return self.pick_ref(voice, mood)

    def pick_ref(self, voice, emotion=None):
        """The reference clip for a voice: of the requested mood when the bank has one (else neutral, else any)."""
        refs = self.bank.get(voice) or []
        if not refs:
            return None
        if not emotion:  # the voice's standing clip: the one chosen in the studio, else the probe test's winner
            chosen = (self.meta.get("standing") or {}).get(voice)
            mine = next((r for r in refs if r["id"] == chosen), None)
            if mine:
                return mine
            probed = [r for r in refs if r.get("probe")]
            if probed:
                return min(probed, key=lambda r: r["probe"]["place"])
        pool = [r for r in refs if emotion and r.get("emotion") == emotion] or [r for r in refs if r.get("emotion") == "neutral"] or refs
        # An engine copies the clip's recording quality and delivery, so take the cleanest clip among the 5-9 s clips at
        # least as typical of the voice as its median clip. Without quality scores: the most typical clip.
        med = sorted(r.get("own_sim", 0) for r in refs)[len(refs) // 2]
        good = [r for r in pool if 5.0 <= r["dur"] <= 9.0 and r.get("own_sim", 0) >= med and "quality" in r]
        if good:
            return max(good, key=lambda r: r["quality"])
        return sorted(pool, key=lambda r: (not 5.0 <= r["dur"] <= 9.0, -r.get("own_sim", 0), -r["dur"]))[0]
