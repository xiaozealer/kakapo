"""Voice banks of a workspace: named sets of voices the studio and the tools speak with, one of them active.

  default           the audiobook's voices (clone/bank/bank.json, built by `kakapo bank`) plus the voices added in
                    the studio; its folder is studio/custom
  any other bank    starts empty (or loaded from a file); its folder is studio/banks/<name>

A bank's folder holds voices.json ({voice: [clip]}), the clips under voices/<voice>/, voice_cards.json (cards for automatic
casting), cast_map.json (which voice a character of a new text got) and bank_meta.json:
  audiobook   also offer the audiobook's voices (true for the default bank only)
  removed     audiobook voices hidden from this bank (the audiobook's own files are never changed, so they can be restored)
  narrator    the voice that reads narration when the bank has no voice named NARRATOR
  rights      on what basis each voice is used ({voice: {"basis", "note", "attested"}}): the same object and bases as an
              imported recording's rights (runtime/policy.py), since a voice made from a recording is that person's
              voice. A voice with no entry reads "unknown" (not stated); a designed voice reads "designed" and is never asked
The active bank is KAKAPO_BANK when set, else the one last chosen in the studio (studio/active_bank.json), else default.

A bank can be saved to one file and loaded from it (export_zip, import_zip): a zip with bank.json (the voices with their
clips' measurements and transcripts, the cards, the narrator, the name lexicon and the character aliases) and the clips'
audio. Loading makes a new bank whose voices are all its own, whatever they were where the file came from.
from_workspace makes a bank out of a finished run of the audiobook steps in another workspace (pipeline/buildbank.py).
"""
import json
import os
import re
import shutil
import zipfile

from kakapo.storage import read_json, write_json

DEFAULT = "default"
META = "bank_meta.json"
KIND = "kakapo-voice-bank"
FORMAT = 1
AUDIO = (".wav", ".flac", ".mp3", ".m4a", ".ogg", ".opus", ".aac")
MAX_FILE_BYTES = 8 * 2**30  # of a bank file's contents once unpacked
MAX_CLIPS = 20000


def valid_name(name):
    """A bank's name is also its folder's name: letters, digits, spaces, dots, dashes, underscores; at most 40 characters."""
    return bool(re.fullmatch(r"[\w .-]{1,40}", name or "")) and not name.startswith(".") and name == name.strip() and name != DEFAULT


ACTIVE = "studio/active_bank.json"  # the bank last chosen in the studio


def locations(root):
    """Everything the voice library is stored in: the default bank's folder, the other banks, the choice of the
    active bank and the bank built by the audiobook steps. What an action may change in the library is observed here."""
    return [folder(root, DEFAULT), os.path.join(root, "studio/banks"), os.path.join(root, ACTIVE), os.path.join(root, "clone/bank")]


def folder(root, name):
    return os.path.join(root, "studio/custom") if name == DEFAULT else os.path.join(root, "studio/banks", name)


def voice_folder(name):
    """The folder name of a voice's clips inside a bank."""
    return re.sub(r"[^\w.-]", "_", name).strip("._") or "voice"


def names(root):
    """The banks of the workspace, the default one first."""
    base = os.path.join(root, "studio/banks")
    others = sorted(d for d in os.listdir(base) if os.path.isfile(os.path.join(base, d, META))) if os.path.isdir(base) else []
    return [DEFAULT] + others


def active(root):
    """The bank in use (see the module text); the default bank when the chosen one no longer exists."""
    name = os.environ.get("KAKAPO_BANK") or read_json(os.path.join(root, ACTIVE), {}).get("bank") or DEFAULT
    return name if name in names(root) else DEFAULT


def set_active(root, name):
    os.makedirs(os.path.join(root, "studio"), exist_ok=True)
    write_json(os.path.join(root, ACTIVE), {"bank": name})


def read_meta(root, name):
    meta = {"audiobook": name == DEFAULT, "removed": [], "narrator": None}
    meta.update(read_json(os.path.join(folder(root, name), META), {}))
    return meta


def write_meta(root, name, meta):
    os.makedirs(folder(root, name), exist_ok=True)
    write_json(os.path.join(folder(root, name), META), meta)


def read_clips(root, name):
    """Read a bank without opening a speech engine or creating cache folders."""
    meta = read_meta(root, name)
    built = read_json(os.path.join(root, "clone/bank/bank.json"), {}) if meta["audiobook"] else {}
    own = read_json(os.path.join(folder(root, name), "voices.json"), {})
    return meta, built, own


def visible_clips(meta, built, own):
    """Compose the active references and the removable history in bank order."""
    active = {v: refs for v, refs in built.items() if v not in meta["removed"]}
    for voice, refs in own.items():
        active[voice] = active.get(voice, []) + refs
    hidden = {}
    for voice, ids in (meta.get("removed_clips") or {}).items():
        if voice in active:
            hidden[voice] = [r for r in active[voice] if r["id"] in ids]
            active[voice] = [r for r in active[voice] if r["id"] not in ids]
    return active, hidden


def voice_names(root, name):
    """The voices a bank offers, as the engine loads them (VoiceBank.load_bank): the audiobook's when it is offered, less
    the hidden ones, and the bank's own."""
    meta, built, own = read_clips(root, name)
    return [v for v in built if v not in meta["removed"]] + [v for v in own if v not in built or v in meta["removed"]]


def _cards(root, name):
    meta = read_meta(root, name)
    cards = read_json(os.path.join(root, "clone/bank/voice_cards.json"), {}) if meta["audiobook"] else {}
    return {**cards, **read_json(os.path.join(folder(root, name), "voice_cards.json"), {})}


NOT_STATED = {"basis": "unknown", "note": "", "attested": None}


def _kept(r):
    """A rights object as kept (basis, note, attested), or None when it is not one."""
    from kakapo.runtime.policy import BASES

    if not isinstance(r, dict) or r.get("basis") not in BASES:
        return None
    return {"basis": r["basis"], "note": str(r.get("note") or "")[:2000], "attested": r.get("attested") if isinstance(r.get("attested"), str) else None}


def rights(root, name, voices=None, cards=None):
    """{voice: rights} for every voice of the bank (voices: its voice names, default voice_names; cards: its voice cards,
    default the bank's). A voice whose card says Breeze TTS 2 designed it reads {"basis": "designed"}: no one's
    recording, so nothing to state; any other voice without a stated basis reads unknown."""
    voices = voice_names(root, name) if voices is None else voices
    cards = _cards(root, name) if cards is None else cards
    kept = read_meta(root, name).get("rights") or {}
    out = {}
    for v in voices:
        if isinstance(cards.get(v), dict) and cards[v].get("designed"):
            out[v] = {"basis": "designed", "note": "", "attested": None}
        else:
            out[v] = _kept(kept.get(v)) or dict(NOT_STATED)
    return out


def set_rights(root, name, voices, basis, note="", when=None, keep_stated=False):
    """State on what basis the voices are used (basis: one of policy.BASES; "unknown" takes the statement back). The
    note is at most 2000 letters. keep_stated: a voice that already has a stated basis keeps it (what a new recording
    added to a voice without saying anything does). ValueError, one plain sentence, for a bad basis or note."""
    from kakapo.project.artifacts import now_iso
    from kakapo.runtime.policy import BASES

    if basis not in BASES:
        raise ValueError(f"The basis must be one of {', '.join(BASES)}.")
    note = str(note or "").strip()
    if len(note) > 2000:
        raise ValueError("A note can be at most 2000 letters long.")
    meta = read_meta(root, name)  # read again before writing: the engine keeps other facts of the bank here
    kept = dict(meta.get("rights") or {})
    for v in voices:
        if keep_stated and (_kept(kept.get(v)) or NOT_STATED)["basis"] != "unknown":
            continue
        if basis == "unknown" and not note:
            kept.pop(v, None)
        else:
            kept[v] = {"basis": basis, "note": note, "attested": when or now_iso()}
    write_meta(root, name, {**meta, "rights": kept})


def forget_rights(root, name, voice):
    """Drop what was stated of a voice that was deleted (a new voice of the same name starts unstated)."""
    meta = read_meta(root, name)
    if voice in (meta.get("rights") or {}):
        write_meta(root, name, {**meta, "rights": {k: v for k, v in meta["rights"].items() if k != voice}})


def free_name(root, wanted):
    """`wanted` made into a valid bank name that is not taken yet ("x", "x 2", "x 3", ...)."""
    base = re.sub(r"[^\w .-]", "_", wanted or "").strip(" .")[:36] or "bank"
    if base == DEFAULT:
        base = "bank"
    taken, name, k = set(names(root)), base, 1
    while name in taken:
        k += 1
        name = f"{base} {k}"
    return name


def create(root, name):
    """A new, empty bank."""
    if not valid_name(name):
        raise ValueError("a bank name is 1-40 letters, digits, spaces, dots, dashes or underscores")
    if name in names(root):
        raise ValueError(f"there is already a bank named {name}")
    write_meta(root, name, {"audiobook": False, "removed": [], "narrator": None})
    return name


def delete(root, name):
    """Delete a bank with its voices and clips. The default bank cannot be deleted."""
    if name == DEFAULT or name not in names(root):
        raise ValueError("no such bank" if name != DEFAULT else "the default bank cannot be deleted")
    shutil.rmtree(folder(root, name))
    if read_json(os.path.join(root, ACTIVE), {}).get("bank") == name:
        set_active(root, DEFAULT)


def export_zip(root, name, voices, cards, narrator, out_path, lexicon=None, aliases=None, rights=None):
    """Save a bank to one file. voices: {voice: [clip]} as the bank offers them (clip["audio"] absolute or relative to the
    workspace); cards: {voice: card}; lexicon: the content of its lexicon file; aliases: {alias: character}; rights:
    {voice: rights} (the rights function's answer), of which the stated ones go with the file.
    Returns {voices, clips, bytes}."""
    listed, n = {}, 0
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_STORED) as z:  # audio does not compress; storing is fast
        for k, (voice, refs) in enumerate(voices.items()):
            for j, r in enumerate(refs):
                src = r["audio"] if os.path.isabs(r["audio"]) else os.path.join(root, r["audio"])
                if not os.path.isfile(src):
                    continue  # a clip whose audio is gone is not worth saving (nor is a voice left without clips)
                member = f"audio/{k:03d}/{j:04d}{os.path.splitext(src)[1].lower() or '.wav'}"
                z.write(src, member)
                listed.setdefault(voice, []).append({**r, "audio": member})
                n += 1
        z.writestr("bank.json", json.dumps({"kind": KIND, "format": FORMAT, "name": name, "narrator": narrator if narrator in listed else None,
                                            "voices": listed, "cards": {v: c for v, c in cards.items() if v in listed},
                                            "lexicon": lexicon or None, "aliases": aliases or {},
                                            "rights": {v: k for v, r in (rights or {}).items() if v in listed and (k := _kept(r)) and k["basis"] != "unknown"}},
                                           ensure_ascii=False, indent=1))
    return {"voices": len(listed), "clips": n, "bytes": os.path.getsize(out_path)}


def import_zip(root, zip_path, name=None, basis="unknown", note=""):
    """Load a bank file as a new bank and return its name. The basis each voice is used on comes with the file when it
    was stated where the file was made; basis and note are stated for the voices it leaves unstated (the default
    leaves them unstated). Raises ValueError for a file that is not a bank."""
    try:
        z = zipfile.ZipFile(zip_path)
    except (zipfile.BadZipFile, OSError) as ex:
        raise ValueError("not a voice-bank file") from ex
    with z:
        try:
            data = json.loads(z.read("bank.json").decode("utf-8"))
        except (KeyError, ValueError) as ex:
            raise ValueError("not a voice-bank file (no bank.json in it)") from ex
        if not isinstance(data, dict) or data.get("kind") != KIND or not isinstance(data.get("voices"), dict):
            raise ValueError("not a voice-bank file")
        if data.get("format", 0) > FORMAT:
            raise ValueError("this bank file was written by a newer version")
        sizes = {i.filename: i.file_size for i in z.infolist()}
        clips = [(voice, r) for voice, refs in data["voices"].items() for r in refs]
        if len(clips) > MAX_CLIPS:
            raise ValueError("too many clips in the bank file")
        for voice, r in clips:  # check everything before anything is written
            member = r.get("audio") if isinstance(r, dict) else None
            if not isinstance(voice, str) or not voice.strip() or not isinstance(member, str) or member not in sizes or not r.get("id") \
                    or not member.startswith("audio/") or ".." in member.split("/") or os.path.splitext(member)[1].lower() not in AUDIO:
                raise ValueError("the bank file is damaged: a clip without usable audio")
        if sum(sizes[r["audio"]] for _, r in clips) > MAX_FILE_BYTES:
            raise ValueError("the bank file is too large")
        bank = free_name(root, name or data.get("name") or os.path.splitext(os.path.basename(zip_path))[0])
        dest = folder(root, bank)
        try:
            voices = {}
            for voice, r in clips:
                rel = os.path.join(os.path.relpath(dest, root), "voices", voice_folder(voice),
                                   re.sub(r"[^\w.-]", "_", str(r["id"])) + os.path.splitext(r["audio"])[1].lower())
                os.makedirs(os.path.dirname(os.path.join(root, rel)), exist_ok=True)
                with z.open(r["audio"]) as src, open(os.path.join(root, rel), "wb") as out:
                    shutil.copyfileobj(src, out)
                voices.setdefault(voice, []).append({**r, "audio": rel, "custom": True})
            os.makedirs(dest, exist_ok=True)
            write_json(os.path.join(dest, "voices.json"), voices)
            cards = data.get("cards") if isinstance(data.get("cards"), dict) else {}
            write_json(os.path.join(dest, "voice_cards.json"), {v: {**c, "reserved": False} if isinstance(c, dict) and c.get("reserved") else c
                                                           for v, c in cards.items() if v in voices})
            if isinstance(data.get("lexicon"), dict) and isinstance(data["lexicon"].get("entries"), list):
                write_json(os.path.join(dest, "lexicon.json"), data["lexicon"])
            if isinstance(data.get("aliases"), dict) and data["aliases"]:
                write_json(os.path.join(dest, "aliases.json"), {str(k): str(v) for k, v in data["aliases"].items()})
            write_meta(root, bank, {"audiobook": False, "removed": [], "narrator": data.get("narrator") if data.get("narrator") in voices else None})
            given = data.get("rights") if isinstance(data.get("rights"), dict) else {}
            stated = {v: k for v, r in given.items() if v in voices and (k := _kept(r)) and k["basis"] != "unknown"}
            if basis != "unknown" or str(note or "").strip():
                set_rights(root, bank, [v for v in voices if v not in stated], basis, note)
            if stated:
                write_meta(root, bank, {**read_meta(root, bank), "rights": {**(read_meta(root, bank).get("rights") or {}), **stated}})
        except Exception:
            shutil.rmtree(dest, ignore_errors=True)
            raise
    return bank


def from_workspace(root, ws, name):
    """Make the bank `name` of the workspace `root` from the bank the audiobook steps built in the workspace `ws`
    (clone/bank/bank.json with its clips, the voice cards, the name lexicon, the character aliases). Returns
    {voices, clips}. Raises ValueError when there is nothing to take or the name is taken."""
    built = read_json(os.path.join(ws, "clone/bank/bank.json"), {})
    if not any(built.values()):
        raise ValueError("no voice was found in the recordings (a voice needs about a minute of consistent, clean speech)")
    create(root, name)
    dest = folder(root, name)
    try:
        voices, n = {}, 0
        for voice, refs in built.items():
            for r in refs:
                src = r["audio"] if os.path.isabs(r["audio"]) else os.path.join(ws, r["audio"])
                if not os.path.isfile(src):
                    continue
                rel = os.path.join(os.path.relpath(dest, root), "voices", voice_folder(voice), re.sub(r"[^\w.-]", "_", str(r["id"])) + os.path.splitext(src)[1].lower())
                os.makedirs(os.path.dirname(os.path.join(root, rel)), exist_ok=True)
                shutil.copyfile(src, os.path.join(root, rel))
                voices.setdefault(voice, []).append({**r, "audio": rel, "custom": True})
                n += 1
        if not voices:
            raise ValueError("the clips of the voices that were found are missing")
        write_json(os.path.join(dest, "voices.json"), voices)
        write_json(os.path.join(dest, "voice_cards.json"), {v: c for v, c in read_json(os.path.join(ws, "clone/bank/voice_cards.json"), {}).items() if v in voices})
        if os.path.exists(os.path.join(ws, "studio/lexicon.json")):
            shutil.copyfile(os.path.join(ws, "studio/lexicon.json"), os.path.join(dest, "lexicon.json"))
        aliases = read_json(os.path.join(ws, "outputs/asr_tags_merge.json"), {}).get("alias_to_canonical", {})
        if aliases:
            write_json(os.path.join(dest, "aliases.json"), aliases)
    except Exception:
        shutil.rmtree(dest, ignore_errors=True)
        raise
    return {"voices": len(voices), "clips": n}
