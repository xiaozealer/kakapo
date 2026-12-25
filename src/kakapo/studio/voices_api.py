"""Studio voice bank, reference clips, speaker assignment and new voice creation."""
import collections
import contextlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path

import soundfile as sf
from fastapi import File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel
from starlette.background import BackgroundTask

from kakapo import config, llm, script
from kakapo import models as catalog
from kakapo.casting import starter
from kakapo.casting.profile import AGES
from kakapo.runtime import policy as licence_policy
from kakapo.script import MOODS
from kakapo.storage import read_json, write_json
from kakapo.studio.books_api import require_book
from kakapo.studio.narration import TakeChanged
from kakapo.studio.voice_audition import AuditionReq, audition, supports_audition
from kakapo.studio.voice_jobs import VoiceJobs, breeze_ready, why_failed
from kakapo.tts import banks

GENDERS = {"male": "男", "female": "女"}  # the form's values -> a voice card's
AGE_KEYS = ["child", "young", "middle", "old"]  # in the order of AGES
AGE_LABELS = dict(zip(AGE_KEYS, AGES))


def voice_profile(gender, age):
    """Accept both the form keys and the stored voice card labels."""
    gender = GENDERS.get(gender, gender)
    age = AGE_LABELS.get(age, age)
    if (gender and gender not in GENDERS.values()) or (age and age not in AGES):
        raise HTTPException(400, "gender must be male or female, and age one of child, young, middle-aged or old")
    return gender, age


class StarterReq(BaseModel):
    lang: str = "en"  # the language of the starter voices' names and sentences: "en" or "zh"


class BankReq(BaseModel):
    name: str


class NarratorReq(BaseModel):
    voice: str


class PresetReq(BaseModel):
    voice: str
    preset: str | None = None  # one of the speech model's own voices (facts `presets`); None: the one it is given


class SaveReference(BaseModel):
    bank: str
    name: str
    source: str
    key: str
    start_s: float
    end_s: float
    project: str | None = None
    text: str = ""
    basis: str


class StandingReq(BaseModel):
    voice: str
    ref_id: str | None = None  # the clip its lines are spoken from; None: the automatic choice


class VoiceRightsReq(BaseModel):
    voice: str
    basis: str  # on what basis the voice is used: mine, licensed, consent or unknown (runtime/policy.BASES)
    note: str = ""  # who recorded it, the licence, where the consent is kept


class ClipReq(BaseModel):
    voice: str
    ref_id: str | None = None  # restore: None brings back every clip removed from the voice


class DesignReq(BaseModel):
    description: str  # the voice, in words (Breeze TTS 2's instruction)
    book: str | None = None  # the book and character the voice is for: it becomes the character's voice in the book
    character: str | None = None
    name: str | None = None  # default: the character's name
    gender: str = ""  # male / female (or 男 / 女): checked against the voice's pitch, and on its card
    age: str = ""  # child / young / middle / old (or AGES)
    lang: str | None = None  # "en" / "zh": the language of its clips (default: the book's, else the description's)


class MoodsReq(BaseModel):
    voice: str  # a voice of the bank: mood clips are made for it from its standing clip (casting/design.voice_moods)


def speech_presets(engine):
    """{voice: the model's own voice it speaks in} when the speech model in use speaks in voices of its own, else {}."""
    p = engine.speech.find()
    try:
        return engine.speech.presets(p) if p is not None and p.manifest.serves("speak/1") else {}
    except Exception as ex:  # a voice bank or card that cannot be read: the voices are shown without
        print(f"the speech model's voices could not be given: {ex}", flush=True)
        return {}


def bank_info(engine):
    return {"current": engine.bank_name, "banks": banks.names(engine.root), "audiobook": engine.meta["audiobook"], "hidden": engine.hidden,
            "default": banks.DEFAULT}


def paused_builds(root, build):
    """Names of bank builds that were stopped or failed and can be continued."""
    base = os.path.join(root, "studio/builds")
    running = build.get("name") if build.get("state") == "running" else None
    return sorted(d for d in os.listdir(base) if d != running and os.path.isdir(os.path.join(base, d))) if os.path.isdir(base) else []


def starter_view(engine):
    """Whether starter voices can be made here now ({ready, model}), and when not, the model to set up for them
    ({need: {id, short, name, download_mb, licence}}; null when none that designs voices runs on this computer)."""
    from kakapo.runtime import setup as su

    P = engine.root
    reg = engine.speech.registry
    p = starter.designer(reg, P, prefer=getattr(engine.speech.find(), "id", None))
    if p is not None:
        return {"ready": True, "model": p.name, "need": None}
    o = starter.offer(reg)
    if o is None:
        return {"ready": False, "model": None, "need": None}
    try:
        mb = su.state(o, P)["missing_mb"]
    except Exception:
        mb = o.variant.size_mb
    return {"ready": False, "model": None,
            "need": {"id": o.id, "short": o.manifest.catalogue.get("id") if o.source == "bundled" else None, "name": o.name, "download_mb": mb,
                     "licence": o.manifest.licence.weights}}


def voice_summary(engine, report, url_of):
    """Describe the active bank at request time, since users can switch banks without restarting."""
    P = engine.root
    minutes = {r["label"]: r["consistent_minutes"] for r in report.get("report", [])}
    cards = script.read_cards(engine.card_files())  # voices automatic casting can choose
    narrator = engine.narrator()
    rights = banks.rights(P, engine.bank_name, engine.voices(), cards)  # on what basis each voice is used (stated by the user)
    own = speech_presets(engine)  # a speech model of its own voices: the one each voice speaks in
    voices = []
    for v in engine.voices():
        refs = engine.bank[v]
        d, made = engine.pick_ref(v), (cards.get(v) or {}).get("designed")
        voices.append({"name": v, "refs": len(refs), "minutes": minutes.get(v), "custom": v in engine.custom_voices and v not in engine.built_voices,
                       "added": len(engine.custom_voices.get(v, [])),
                       "castable": v in cards, "rights": rights[v],
                       # a voice Breeze TTS 2 designed (casting/design.py): what it was made from, for whom, and its checks
                       "designed": {k: made.get(k) for k in ("model", "description", "book", "title", "character", "extra", "flag", "lang")} if made else None,
                       "moods": sorted({r.get("emotion", "neutral") for r in refs}, key=lambda m: MOODS.index(m) if m in MOODS else 99),
                       # mood clips Breeze TTS 2 made for it (casting/design.voice_moods): {mood: clips}
                       "made_moods": dict(collections.Counter(r.get("emotion") for r in refs if r.get("made") == config.BREEZE)),
                       "default_ref": d["id"] if d else None, "sample": url_of(d["audio"]) if d else None, "preset": own.get(v)})
    voices.sort(key=lambda x: (x["name"] != narrator, x["custom"], -(x["minutes"] or 0)))
    offered = config.BREEZE in catalog.BY_ID
    words = None
    if offered:
        from kakapo.casting import design

        words = design.page_words()
    return {"voices": voices, "narrator": narrator, "bank": bank_info(engine), "starter": starter_view(engine),
            "can_audition": supports_audition(engine.speech.find()),
            "can_design": breeze_ready(), "design_offered": offered, "design_words": words}


def mount(app, engine, *, shelf, jobs: VoiceJobs, editor, url_of, ensure_llm, narration, plans, builder=None, splitter=None, bank_builder=None):
    """Manage the active voice bank, including its imports and speaker assignments."""
    P, CACHE = engine.root, engine.cache
    bank_build = jobs.bank
    SPLITTER = splitter or [config.diarize_python(), "-m", "kakapo.pipeline.speakers"]

    def building(module, given):
        """The command that builds a voice or a bank, and what its environment adds. 400 when that is not set up."""
        python = config.building_python()
        if given:
            return given, {}
        if python != config.pipeline_python() and not catalog.env_complete("pipeline", python):
            raise HTTPException(400, "Building a voice needs PyTorch, which comes with MERaLiON-SER. Set it up in Models, then try again.")
        return [python, "-m", f"kakapo.pipeline.{module}"], {"KAKAPO_PIPELINE_PYTHON": python}

    splits = {}  # several-speakers upload job id -> its state
    builds = {}  # upload job id -> its state

    @app.get("/api/refs")
    def refs(voice: str, removed: bool = False):
        """A voice's clips; removed=true: the clips taken out of it (remove_ref), which can be restored."""
        return [{**r, "url": url_of(r["audio"])} for r in (engine.removed_clips if removed else engine.bank).get(voice, [])]

    @app.post("/api/voices/audition")
    def audition_voice(r: AuditionReq):
        """Hear one neutral test line and its local review. No voice or chapter changes."""
        from kakapo.runtime import protocol
        from kakapo.tts.engine import Cancelled

        try:
            return audition(narration, plans, r, shelf=shelf)
        except TakeChanged as ex:
            raise HTTPException(409, "The voice, clip or model changed. Reopen the voice and try again.") from ex
        except (Cancelled, protocol.Cancelled) as ex:
            raise HTTPException(409, "cancelled") from ex
        except ValueError as ex:
            raise HTTPException(400, str(ex)) from ex
        except (OSError, RuntimeError, protocol.WorkerError) as ex:
            raise HTTPException(503, "Could not render or check this voice on this computer.") from ex

    @app.post("/api/voices/starter")
    def starter_voices(r: StarterReq):
        """Make the starter voices this bank lacks (a narrator, a woman and a man, each designed from a description by a
        speech model set up here) and put them in the bank: {voices: [{name, key, seed, flag}], narrator, model}. 400
        when no model that designs voices is set up, with the sentence for the user."""
        reg = engine.speech.registry
        p = starter.designer(reg, P, prefer=getattr(engine.speech.find(), "id", None))
        if p is None:
            raise HTTPException(400, "no speech model that designs voices is set up here yet: set one up under Models")
        if reason := jobs.bank_busy():
            raise HTTPException(409, reason)
        try:
            return starter.make(engine, p, engine.speech.design, lang=r.lang, log=lambda m: print(m, flush=True))
        except starter.StarterError as ex:
            raise HTTPException(500, str(ex)) from ex
        except ValueError as ex:  # the model could not start here, or the run failed as a whole
            raise HTTPException(400, str(ex)) from ex
        except Exception as ex:
            if type(ex).__name__ == "Cancelled":
                raise HTTPException(409, "cancelled") from ex
            raise HTTPException(500, f"the starter voices could not be made: {ex}") from ex

    @app.post("/api/voice")
    async def add_voice(name: str = Form(...), text: str = Form(...), file: UploadFile = File(...)):
        name, text = name.strip(), text.strip()
        if not name or not text:
            raise HTTPException(400, "name and transcript are required")
        raw = os.path.join(engine.custom, f"upload_{int(time.time())}_{re.sub(r'[^A-Za-z0-9._-]', '_', file.filename or 'clip')}")
        with open(raw, "wb") as f:
            f.write(await file.read())
        wav = raw.rsplit(".", 1)[0] + ".wav"
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", raw, "-ac", "1", "-ar", "32000", wav], check=True)
        dur = sf.info(wav).duration
        if not 3.0 <= dur <= 10.5:
            raise HTTPException(400, f"clip is {dur:.1f}s; a reference clip must be 3-10 s long")
        ref = engine.add_custom_voice(name, wav, text)
        return {"ok": True, "voice": name, "ref_id": ref["id"]}

    def room_to_build():
        """The builder is a process of its own, which cannot see or unload the models that are idle in this one."""
        from kakapo import memory

        memory.make_room("the voice builder", memory.need_of("asr", 7.0))

    def busy_or_409():
        """Voices are built one at a time, and not while a bank is being built."""
        if any(b["state"] == "running" for b in builds.values()) or any(x["state"] == "running" for x in splits.values()):
            raise HTTPException(409, "another voice is being built; wait for it to finish")
        if bank_build.get("state") == "running":
            raise HTTPException(409, f"the voice bank {bank_build['name']} is being built; wait for it or cancel it")

    def save_uploads(files, folder):
        """Each uploaded file in a folder of its own under `folder`, so it keeps its own name (shown with its clips)."""
        paths = []
        for k, f in enumerate(files):
            os.makedirs(os.path.join(folder, str(k)))
            paths.append(os.path.join(folder, str(k), re.sub(r"[^\w. -]", "_", os.path.basename(f.filename)).strip() or "audio"))
            with open(paths[-1], "wb") as out:
                shutil.copyfileobj(f.file, out)
        return paths

    def check_voice_name(name):
        """A new voice, or more clips for a voice of the bank (an audiobook voice's included: they join its own clips)."""
        if not name or len(name) > 40 or name == "OTHER" or (name == "NARRATOR" and name not in engine.built_voices):
            raise HTTPException(400, "give the voice a name (at most 40 characters)")

    def check_basis(basis, note):
        """The basis a recording's voice is used on, as the form gives it (Not stated is allowed: it is shown, and counted
        by the licence check)."""
        if basis not in licence_policy.BASES:
            raise HTTPException(400, f"the basis must be one of {', '.join(licence_policy.BASES)}")
        if len(note.strip()) > 2000:
            raise HTTPException(400, "a note can be at most 2000 letters long")

    def state_rights(bank, voices, basis, note):
        """Keep the basis of voices just made from recordings; saying nothing never takes back what was said before."""
        if voices and (basis != "unknown" or note.strip()):
            banks.set_rights(P, bank, voices, basis, note, keep_stated=basis == "unknown")

    def run_build(job, cmd, folder, more):
        st = builds[job]
        try:
            room_to_build()
            env = dict(config.child_env(), KAKAPO_BANK=st["bank"], **more)  # the builder adds the voice to the bank it was uploaded to
            code = jobs.follow(cmd, st, env, key=job)
            engine.load_bank()  # the child added the clips to the bank's voices.json
            end = dict(state="done", frac=1.0, stage="done") if code == 0 and st.get("result") else dict(state="failed", error=why_failed(st, code))
            if end["state"] == "done":
                state_rights(st["bank"], [st["voice"]], st["basis"], st["note"])
        except Exception as ex:
            end = dict(state="failed", error=str(ex))
        # the uploaded files go before the state says the build has ended: whoever sees "done" finds none left
        # (the state used to change first, and a page or a test that looked at once could still find the folder)
        shutil.rmtree(folder, ignore_errors=True)
        st.update(end, secs=round(time.time() - st["started"], 1))
        print(f"voice upload {st['voice']}: {st['state']} in {st['secs']} s" + (f" ({st.get('error')})" if st["state"] == "failed" else ""), flush=True)

    @app.post("/api/voices/upload")
    async def upload_voice(name: str = Form(...), files: list[UploadFile] = File(...), clean: bool = Form(False),
                           gender: str = Form(""), age: str = Form(""), about: str = Form(""),
                           basis: str = Form("unknown"), note: str = Form("")):
        """Recordings of one speaker -> clips of a new voice (or more clips for a voice added before). Runs in the background:
        poll /api/voices/upload/{job}. gender (male/female) and age (child/young/middle/old) write a voice card, so automatic
        casting can choose the voice; the card keeps them as the casting LLM reads them (男/女, AGES). basis and note: on
        what basis the voice is used (mine, licensed, consent; unknown: not stated), kept with the voice once it is made."""
        name = name.strip()
        check_voice_name(name)
        check_basis(basis, note)
        gender, age = voice_profile(gender, age)
        busy_or_409()
        run, more = building("addvoice", builder)
        files = [f for f in files if f.filename]
        if not files:
            raise HTTPException(400, "choose at least one audio file")
        job = uuid.uuid4().hex[:10]
        folder = os.path.join(engine.custom, "uploads", job)  # uploaded files while their voice is being built
        os.makedirs(folder)
        paths = save_uploads(files, folder)
        cmd = [*run, *paths, f"--name={name}"] + (["--clean"] if clean else []) + ([f"--gender={gender}"] if gender else []) \
            + ([f"--age={age}"] if gender and age else []) + ([f"--about={about.strip()}"] if gender and about.strip() else [])  # "=": a value may start with "-"
        builds[job] = {"job": job, "voice": name, "state": "running", "stage": "starting", "frac": 0.0, "msg": "", "log": [],
                       "files": len(paths), "clean": clean, "started": time.time(), "bank": engine.bank_name, "basis": basis, "note": note}
        threading.Thread(target=run_build, args=(job, cmd, folder, more), daemon=True).start()
        return {"job": job}

    @app.get("/api/voices/upload/{job}")
    def upload_status(job: str):
        st = builds.get(job)
        if st is None:
            raise HTTPException(404, "no such upload")
        return {k: v for k, v in st.items() if k not in ("log", "note")} | {"elapsed_s": round(time.time() - st["started"], 1)}

    # ---------------- designed voices (casting/design.py): from a description, for a character no voice fits
    @app.get("/api/design/suggest")
    def design_suggest(book: str, character: str):
        """A description for a book's character's voice: their profile from the whole book (their lines split so far and
        the sentences that name them) and the voice's pitch, timbre and pace chosen for it (chat model). A character whose
        voice was designed before gets that voice's description, to edit."""
        from kakapo.casting import design
        from kakapo.casting.cast import profile_of

        b = require_book(shelf, book)
        own, mentions = design.book_evidence(shelf, book, character)
        lang = design.lang_of([x["text"] for x in own] + mentions[:10] or [b["title"]])
        cards = script.read_cards(engine.card_files())
        voice = b.get("characters", {}).get(character)
        made = (cards.get(voice) or {}).get("designed") if voice else None
        if not ensure_llm():
            raise HTTPException(503, llm.why_not())
        prof = profile_of(character, [x["text"] for x in own], mentions)
        desc = made["description"] if made and made.get("character") == character else design.describe(character, prof, [x["text"] for x in own], lang)
        keys = {v: k for k, v in GENDERS.items()}
        return {"description": desc, "profile": prof, "lang": lang, "lines": len(own), "mentions": len(mentions), "voice": voice if made else None,
                "gender": keys.get(prof.get("gender"), ""), "age": dict(zip(AGES, AGE_KEYS)).get(prof.get("age"), "")}

    def run_design_job(job, spec):
        st = builds[job]
        try:
            res = jobs.run_design([spec], st)
            v = (res.get("voices") or [{}])[0]
            if not v.get("voice"):
                raise RuntimeError(v.get("error") or why_failed(st, 1))
            st["voice"], st["flag"], st["description"] = v["voice"], v.get("flag") or [], v.get("description")
            if spec.get("book") and spec.get("extra") is None and st.get("character"):
                shelf.update(spec["book"], characters={st["character"]: v["voice"]})
            end = dict(state="done", frac=1.0, stage="done")
        except Exception as ex:
            end = dict(state="failed", error=str(ex))
        st.update(end, secs=round(time.time() - st["started"], 1))
        print(f"voice design {st['voice']}: {st['state']} in {st['secs']} s" + (f" ({st.get('error')})" if st["state"] == "failed" else ""), flush=True)

    @app.post("/api/voices/design")
    def design_voice(r: DesignReq):
        """Design a voice from a description (Breeze TTS 2), in the background: poll /api/voices/upload/{job}, as for an
        upload. For a book's character the voice becomes theirs in the book; designing for them again replaces the voice
        designed before (lines made with it are made again)."""
        from kakapo.casting import design
        from kakapo.casting.cast import MAIN_LINES

        if not breeze_ready():
            raise HTTPException(400, "Breeze TTS 2 is not installed: install it under Models (Mac only; research and non-commercial use)")
        desc = re.sub(r"\s+", " ", r.description or "").strip()
        if len(desc) < 4 or len(desc) > 400:
            raise HTTPException(400, "describe the voice in a few words (at most 400 characters)")
        gender, age = voice_profile(r.gender, r.age)
        busy_or_409()
        if jobs.design_lock.locked():
            raise HTTPException(409, "a voice is being designed; wait for it to finish")
        prof = {"gender": gender or "不明", "age": age or "不明"}
        cards = script.read_cards(engine.card_files())
        if r.book:
            b = require_book(shelf, r.book)
            character = (r.character or "").strip()
            if not character:
                raise HTTPException(400, "say which character of the book the voice is for")
            own, mentions = design.book_evidence(shelf, r.book, character)
            lang = r.lang or design.lang_of([x["text"] for x in own] + mentions[:10] or [desc])
            counts = shelf.character_counts(r.book)
            mains = [v for c, v in b.get("characters", {}).items() if counts.get(c, 0) >= MAIN_LINES and c != character]
            name = (r.name or "").strip() or design.voice_name(engine, cards, character, b["title"], r.book)
            spec = {"character": character, "name": name, "description": desc, "profile": prof, "lines": own, "lang": lang,
                    "moods": design.moods_of(own) if own else None, "book": r.book, "title": b["title"], "avoid": mains}
        else:
            name = (r.name or "").strip()
            character = name
            lang = r.lang or design.lang_of([desc])
            spec = {"character": name, "name": name, "description": desc, "profile": prof, "lines": [], "lang": lang}
        check_voice_name(name)
        if name in engine.bank and not (cards.get(name) or {}).get("designed"):
            raise HTTPException(400, f"there is a voice named {name} that was not designed; choose another name")
        job = uuid.uuid4().hex[:10]
        builds[job] = {"job": job, "voice": name, "state": "running", "stage": "starting", "frac": 0.0, "msg": "", "log": [], "files": 0, "clean": False,
                       "started": time.time(), "bank": engine.bank_name, "design": True, "character": character if r.book else None, "book": r.book}
        threading.Thread(target=run_design_job, args=(job, spec), daemon=True).start()
        return {"job": job, "voice": name}

    def run_moods_job(job, voice):
        st = builds[job]
        try:
            res = jobs.run_design([{"moods_for": voice}], st)
            v = (res.get("voices") or [{}])[0]
            if v.get("error") or "moods" not in v:
                raise RuntimeError(v.get("error") or why_failed(st, 1))
            st.update(made=v["moods"], kept_own=v.get("kept_own") or {}, clips=v.get("clips", 0))
            end = dict(state="done", frac=1.0, stage="done")
        except Exception as ex:
            end = dict(state="failed", error=str(ex))
        st.update(end, secs=round(time.time() - st["started"], 1))
        print(f"mood clips of {voice}: {st['state']} in {st['secs']} s" + (f" ({st.get('error')})" if st["state"] == "failed" else ""), flush=True)

    @app.post("/api/voices/moods")
    def make_moods(r: MoodsReq):
        """Mood clips for a voice of the bank, made by Breeze TTS 2 from its standing clip for the moods it has too few of
        its own clips of, in the background (poll /api/voices/upload/{job}). Lines with a mood are then spoken from them
        (VoiceBank.mood_ref). Made again, the old ones go."""
        if not breeze_ready():
            raise HTTPException(400, "Breeze TTS 2 is not installed: install it under Models (Mac only; research and non-commercial use)")
        if r.voice not in engine.bank:
            raise HTTPException(404, f"no voice {r.voice} in this bank")
        busy_or_409()
        if jobs.design_lock.locked():
            raise HTTPException(409, "a voice is being designed; wait for it to finish")
        job = uuid.uuid4().hex[:10]
        builds[job] = {"job": job, "voice": r.voice, "state": "running", "stage": "starting", "frac": 0.0, "msg": "", "log": [], "files": 0, "clean": False,
                       "started": time.time(), "bank": engine.bank_name, "design": True, "moods": True}
        threading.Thread(target=run_moods_job, args=(job, r.voice), daemon=True).start()
        return {"job": job, "voice": r.voice}

    # ---------------- recordings with several speakers: find the speakers, then a voice for each one the user names
    def run_split(job, cmd):
        st = splits[job]
        try:
            code = jobs.follow(cmd, st, config.child_env(), key=job)
            found = (st.pop("result", None) or {}).get("speakers") if code == 0 else None
            if not found:
                raise RuntimeError(why_failed(st, code))
            with open(os.path.join(st["folder"], "out", "speakers.json")) as f:
                st["audio"] = json.load(f)["audio"]
            st["spans"] = {x["id"]: x["spans"] for x in found}
            st.update(state="choose", stage="choose", frac=1.0, msg="",
                      speakers=[{"id": x["id"], "seconds": x["seconds"], "sample": url_of(x["sample"])} for x in found])
        except Exception as ex:
            st.update(state="failed", error=str(ex))
            shutil.rmtree(st["folder"], ignore_errors=True)
        st["secs"] = round(time.time() - st["started"], 1)
        print(f"speakers of an upload: {st['state']} in {st['secs']} s" + (f" ({st.get('error')})" if st["state"] == "failed" else f", {len(st.get('speakers', []))} found"), flush=True)

    def run_split_voices(job, names, run, more):
        st = splits[job]
        added, errors = [], []
        env = dict(config.child_env(), KAKAPO_BANK=st["bank"], **more)
        try:
            room_to_build()
            for k, (sid, name) in enumerate(names.items()):
                part = {"stage": "starting", "frac": 0.0, "msg": "", "log": []}
                st.update(stage=f"{name} ({k + 1} of {len(names)})", frac=k / len(names), msg="")
                spans = os.path.join(st["folder"], f"spans_{sid}.json")
                with open(spans, "w") as f:
                    json.dump({st["audio"]: st["spans"][sid]}, f)
                card = (st.get("cards") or {}).get(sid) or {}
                about = [f"--{k}={card[k]}" for k in ("gender", "age", "about") if card.get(k)] if card.get("gender") else []
                code = jobs.follow([*run, st["audio"], f"--name={name}", f"--spans={spans}", *about] + (["--clean"] if st["clean"] else []), part, env, key=job)
                if code == 0 and part.get("result"):
                    added.append({"voice": name, "clips": part["result"]["clips"]})
                    state_rights(st["bank"], [name], *st["rights"].get(sid, (st["basis"], st["note"])))
                else:
                    errors.append(f"{name}: {why_failed(part, code)}")
            engine.load_bank()
            end = dict(state="done" if added else "failed", stage="done", frac=1.0, result={"voices": added, "errors": errors},
                       error="; ".join(errors) if not added else None)
        except Exception as ex:
            end = dict(state="failed", error=str(ex))
        shutil.rmtree(st["folder"], ignore_errors=True)  # before the state says it has ended, as in run_build
        st.update(end, secs=round(time.time() - st["started"], 1))

    @app.post("/api/voices/split")
    async def split_voices(files: list[UploadFile] = File(...), clean: bool = Form(False), speakers: int = Form(0),
                           basis: str = Form("unknown"), note: str = Form("")):
        """Recordings of one conversation -> the speakers in it, each with a sample (poll /api/voices/split/{job}); then
        POST the names of the ones to keep to /api/voices/split/{job}. speakers: how many there are, when known (0 = estimate).
        basis and note: on what basis the speakers' voices are used, as for one speaker (each can be given its own when named)."""
        check_basis(basis, note)
        busy_or_409()
        files = [f for f in files if f.filename]
        if not files:
            raise HTTPException(400, "choose at least one audio file")
        for old in [j for j, x in splits.items() if x["state"] == "choose"]:  # an upload nobody finished: its files are dropped
            shutil.rmtree(splits.pop(old)["folder"], ignore_errors=True)
        job = uuid.uuid4().hex[:10]
        folder = os.path.join(engine.custom, "uploads", job)
        os.makedirs(folder)
        paths = save_uploads(files, folder)
        splits[job] = {"job": job, "state": "running", "stage": "starting", "frac": 0.0, "msg": "", "log": [], "folder": folder, "clean": clean,
                       "bank": engine.bank_name, "started": time.time(), "basis": basis, "note": note, "rights": {}}
        cmd = [*SPLITTER, *paths, f"--out={os.path.join(folder, 'out')}"] + ([f"--speakers={speakers}"] if speakers > 0 else [])
        threading.Thread(target=run_split, args=(job, cmd), daemon=True).start()
        return {"job": job}

    @app.get("/api/voices/split/{job}")
    def split_status(job: str):
        st = splits.get(job)
        if st is None:
            raise HTTPException(404, "no such upload")
        return {k: v for k, v in st.items() if k not in ("log", "folder", "spans", "audio", "note", "rights")} | {"elapsed_s": round(time.time() - st["started"], 1)}

    @app.post("/api/voices/split/{job}")
    def name_speakers(job: str, names: dict[str, str | dict]):
        """names: {speaker id: voice name, or {name, gender, age, about, basis, note}} for the speakers to keep; each becomes a
        voice of the bank the upload was made in (with gender, its voice card for automatic casting, as for a single upload;
        with basis, on what basis it is used, else the basis the upload was made with)."""
        st = splits.get(job)
        if st is None or st["state"] != "choose":
            raise HTTPException(404, "no speakers are waiting to be named")
        cards = {sid: n for sid, n in names.items() if isinstance(n, dict)}
        names = {sid: (n.get("name") if isinstance(n, dict) else n) for sid, n in names.items()}
        names = {sid: n.strip() for sid, n in names.items() if isinstance(n, str) and n.strip()}
        st["cards"] = {sid: {k: str(c.get(k) or "").strip() for k in ("gender", "age", "about")} for sid, c in cards.items() if sid in names}
        for c in st["cards"].values():  # the form's values (male, young, ...) as the voice card keeps them, as for one speaker
            c["gender"], c["age"] = voice_profile(c["gender"], c["age"])
        rights = {sid: (str(c.get("basis") or "unknown"), str(c.get("note") or "")) for sid, c in cards.items() if sid in names and "basis" in c}
        for basis, note in rights.values():
            check_basis(basis, note)
        if not names or any(sid not in st["spans"] for sid in names):
            raise HTTPException(400, "name at least one of the speakers that were found")
        if len(set(names.values())) != len(names):
            raise HTTPException(400, "give each speaker a different name")
        if st["bank"] != engine.bank_name:
            raise HTTPException(409, f"these speakers were found for the bank {st['bank']}; switch back to it first")
        for n in names.values():
            check_voice_name(n)
        run, more = building("addvoice", builder)
        st.update(state="running", stage="starting", frac=0.0, started=time.time(), rights=rights)
        threading.Thread(target=run_split_voices, args=(job, names, run, more), daemon=True).start()
        return {"ok": True}

    @app.delete("/api/voices/split/{job}")
    def drop_split(job: str):
        """Forget an upload whose speakers were found but not named."""
        st = splits.get(job)
        if st is not None and st["state"] == "choose":
            shutil.rmtree(splits.pop(job)["folder"], ignore_errors=True)
        return {"ok": True}

    @app.delete("/api/voices/{name}")
    def remove_voice(name: str):
        """Remove a voice from the bank in use: one added in the studio is deleted with its clips and card, an audiobook
        voice is hidden from this bank (and can be restored; clips added to it in the studio are deleted). Characters cast to it are cast again on the next split."""
        engine.forgotten = 0
        how = engine.remove_voice(name)
        if how is None:
            raise HTTPException(404, "this bank has no such voice")
        if how == "deleted":  # a new voice of the same name starts with nothing stated
            banks.forget_rights(P, engine.bank_name, name)
        cast_map = read_json(engine.cast_map, {})
        if any(m.get("voice") == name for m in cast_map.values()):
            write_json(engine.cast_map, {c: m for c, m in cast_map.items() if m.get("voice") != name})
        if engine.forgotten:  # a deleted voice's generated lines go with it (base.forget_clips)
            print(f"voice {name} removed: {engine.forgotten} files generated from its clips deleted from the cache", flush=True)
        return {"ok": True, "how": how}

    # ---------------- voice banks: start empty, switch, save to a file, load from a file
    def idle_or_409():
        busy_or_409()
        if engine.lock.locked():
            raise HTTPException(409, "a line is being generated; stop it or wait")

    def switch_to(name):
        engine.use_bank(name)
        banks.set_active(P, name)  # the tools and the next start use it too
        return {"ok": True, "bank": bank_info(engine)}

    @app.get("/api/banks")
    def list_banks():
        return bank_info(engine)

    @app.post("/api/bank")
    def use_bank(r: BankReq):
        """Switch to another voice bank."""
        idle_or_409()
        if r.name not in banks.names(P):
            raise HTTPException(404, "no such voice bank")
        return switch_to(r.name)

    @app.post("/api/banks")
    def new_bank(r: BankReq):
        """A new, empty voice bank, and switch to it: a fresh start."""
        idle_or_409()
        try:
            banks.create(P, r.name.strip())
        except ValueError as ex:
            raise HTTPException(400, str(ex)) from ex
        return switch_to(r.name.strip())

    @app.delete("/api/banks/{name}")
    def delete_bank(name: str):
        """Delete a voice bank with its voices and clips (not the default one); the default bank is used afterwards."""
        idle_or_409()
        if name == banks.DEFAULT or name not in banks.names(P):
            raise HTTPException(400, "the default bank cannot be deleted" if name == banks.DEFAULT else "no such voice bank")
        if engine.bank_name == name:
            switch_to(banks.DEFAULT)
        banks.delete(P, name)
        return {"ok": True, "bank": bank_info(engine)}

    @app.post("/api/bank/restore")
    def restore_voices():
        """Bring back the audiobook voices that were removed from this bank."""
        return {"ok": True, "restored": engine.restore_voices(), "bank": bank_info(engine)}

    @app.post("/api/bank/narrator")
    def set_narrator(r: NarratorReq):
        """Choose the voice that reads narration (for a bank that has no voice named NARRATOR)."""
        if "NARRATOR" in engine.bank:
            raise HTTPException(400, "this bank has a narrator voice of its own")
        try:
            engine.set_narrator(r.voice)
        except ValueError as ex:
            raise HTTPException(404, str(ex)) from ex
        return {"ok": True, "narrator": engine.narrator()}

    @app.post("/api/voice/preset")
    def set_preset(r: PresetReq):
        """Choose which of the speech model's own voices a voice of the bank speaks in (kept with the bank, for that model;
        None: back to the one it is given). Only for a model that speaks in its own voices (facts `presets`)."""
        p = engine.speech.find()
        ids = {x["id"] for x in engine.speech.facts()["presets"]}
        if p is None or not ids:
            raise HTTPException(400, "the speech model in use clones the voices from their clips: it has no voices of its own")
        if r.preset is not None and r.preset not in ids:
            raise HTTPException(400, f"{p.name} has no voice {r.preset!r}")
        try:
            engine.set_preset(p.id, r.voice, r.preset)
        except ValueError as ex:
            raise HTTPException(404, str(ex)) from ex
        return {"ok": True, "presets": speech_presets(engine)}

    @app.post("/api/voice/save-reference")
    def save_reference(r: SaveReference):
        """Explicitly copy a reviewed excerpt into the bank, independently of using it for a take."""
        from kakapo.studio.reference_api import resolve_selection

        name = r.name.strip()
        check_voice_name(name)
        check_basis(r.basis, "")
        if r.basis == "unknown":
            raise HTTPException(400, "Confirm permission to save this recording.")
        if r.bank != engine.bank_name:
            raise HTTPException(409, "The voice bank changed. Choose the voice again.")
        try:
            key = resolve_selection(P, r.project, r.source, r.start_s, r.end_s)
        except (ValueError, sf.LibsndfileError, FileNotFoundError) as ex:
            raise HTTPException(400, str(ex)) from None
        if key != r.key:
            raise HTTPException(409, "This recording changed. Review the selection again.")
        source = plans.artifacts.path(key)
        # Keep an independent file: forgetting this voice must not remove project audio.
        busy_or_409()
        if r.bank != engine.bank_name:
            raise HTTPException(409, "The voice bank changed. Choose the voice again.")
        ref_id = "custom_" + uuid.uuid4().hex[:16]
        path = Path(engine.custom) / (ref_id + ".wav")
        previous = engine.pick_ref(name) if name in engine.bank else None
        ref = {"id": ref_id, "audio": os.path.relpath(path, P), "text": r.text.strip(),
               "dur": sf.info(source).duration, "emotion": "neutral", "emotion_score": 0, "custom": True}
        shutil.copyfile(source, path)
        engine.add_custom_clips(name, [ref])
        if previous and engine.pick_ref(name)["id"] != previous["id"]:
            engine.set_standing(name, previous["id"])
        if not previous or banks.rights(P, r.bank, [name])[name]["basis"] == "unknown":
            state_rights(r.bank, [name], r.basis, "")
        return {"voice": name, "ref_id": ref_id}

    @app.post("/api/voice/standing")
    def set_standing(r: StandingReq):
        """Choose the clip a voice's lines are spoken from when a line has none of its own (kept with the bank)."""
        try:
            engine.set_standing(r.voice, r.ref_id)
        except ValueError as ex:
            raise HTTPException(404, str(ex)) from ex
        d = engine.pick_ref(r.voice)
        return {"ok": True, "default_ref": d["id"] if d else None}

    @app.post("/api/voice/rights")
    def set_voice_rights(r: VoiceRightsReq):
        """State on what basis a voice of the bank in use is used (kept with the bank; unknown: not stated). A designed
        voice is no one's recording and has none."""
        if r.voice not in engine.bank:
            raise HTTPException(404, "this bank has no such voice")
        if (script.read_cards(engine.card_files()).get(r.voice) or {}).get("designed"):
            raise HTTPException(400, "a designed voice is no one's recording: there is no basis to state")
        check_basis(r.basis, r.note)
        banks.set_rights(P, engine.bank_name, [r.voice], r.basis, r.note)
        return {"ok": True, "rights": banks.rights(P, engine.bank_name, [r.voice])[r.voice]}

    @app.post("/api/refs/remove")
    def remove_ref(r: ClipReq):
        """Take a clip out of a voice (kept, and can be restored): its lines are spoken from another clip."""
        if r.voice not in engine.bank:
            raise HTTPException(404, "this bank has no such voice")
        try:
            engine.remove_clip(r.voice, r.ref_id)
        except ValueError as ex:
            raise HTTPException(400, str(ex)) from ex
        d = engine.pick_ref(r.voice)
        return {"ok": True, "default_ref": d["id"] if d else None, "clips": len(engine.bank[r.voice])}

    @app.post("/api/refs/restore")
    def restore_refs(r: ClipReq):
        if r.voice not in engine.bank:
            raise HTTPException(404, "this bank has no such voice")
        back = engine.restore_clips(r.voice, None if r.ref_id is None else [r.ref_id])
        d = engine.pick_ref(r.voice)
        return {"ok": True, "restored": back, "default_ref": d["id"] if d else None, "clips": len(engine.bank[r.voice])}

    @app.get("/api/bank/export")
    def export_bank():
        """The bank in use as one file (voices, clips, cards) that can be kept or loaded elsewhere."""
        if not engine.bank:
            raise HTTPException(400, "this voice bank has no voices to save")
        out = os.path.join(CACHE, f"bank_export_{uuid.uuid4().hex[:8]}.zip")
        name = "audiobook" if engine.bank_name == banks.DEFAULT else engine.bank_name
        cards = script.read_cards(engine.card_files())
        banks.export_zip(P, name, engine.bank, cards, engine.narrator(), out, lexicon=read_json(engine.lexicon_path, None),
                         aliases=engine.aliases(), rights=banks.rights(P, engine.bank_name, list(engine.bank), cards))
        return FileResponse(out, media_type="application/zip", filename=f"{name}.voicebank.zip", background=BackgroundTask(os.remove, out))  # not kept here

    @app.post("/api/banks/import")
    async def import_bank(file: UploadFile = File(...), name: str = Form(""), basis: str = Form("unknown"), note: str = Form("")):
        """Load a saved bank file as a new voice bank, and switch to it. The basis each voice is used on comes with the
        file where it was stated; basis and note state it for the others. unstated: how many voices are left unstated."""
        check_basis(basis, note)
        idle_or_409()
        tmp = os.path.join(CACHE, f"bank_import_{uuid.uuid4().hex[:8]}.zip")
        try:
            with open(tmp, "wb") as out:
                shutil.copyfileobj(file.file, out)
            stem = re.sub(r"(\.voicebank)?\.zip$", "", os.path.basename(file.filename or ""), flags=re.I)
            made = banks.import_zip(P, tmp, name.strip() or stem or None, basis, note)
        except ValueError as ex:
            raise HTTPException(400, str(ex)) from ex
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        return switch_to(made) | {"unstated": sum(r["basis"] == "unknown" for r in banks.rights(P, made).values())}

    # ---------------- a voice bank from an audiobook's recordings (pipeline/buildbank.py in a child process; can take hours)
    def run_bank_build(cmd, more):
        st = bank_build
        try:
            env = dict(config.child_env(), **more)
            env.pop("KAKAPO_BANK", None)
            code = jobs.follow(cmd, st, env, key="bank", own_group=True)  # its own process group: Cancel stops the step it is running too
            if st.get("cancelled"):
                st.update(state="cancelled", stage="cancelled")
            elif code == 0 and st.get("result"):
                state_rights(st["name"], banks.voice_names(P, st["name"]), st["basis"], st["note"])
                with contextlib.suppress(FileNotFoundError):
                    os.remove(os.path.join(P, "studio/builds", f"{st['name']}.rights.json"))
                st.update(state="done", frac=1.0, stage="done")
            else:
                st.update(state="failed", error=why_failed(st, code))
        except Exception as ex:
            st.update(state="failed", error=str(ex))
        st["secs"] = round(time.time() - st["started"], 1)
        print(f"voice bank {st['name']}: {st['state']} in {st['secs']} s" + (f" ({st.get('error')})" if st["state"] == "failed" else ""), flush=True)

    def bank_build_status():
        if not bank_build:
            return {"state": "none", "unfinished": unfinished_builds()}
        return {k: v for k, v in bank_build.items() if k not in ("log", "note")} | {"elapsed_s": round(time.time() - bank_build["started"], 1), "unfinished": unfinished_builds()}

    def unfinished_builds():
        return paused_builds(P, bank_build)

    @app.post("/api/banks/build")
    async def build_bank(name: str = Form(...), files: list[UploadFile] = File([]), folder: str = Form(""),
                         basis: str = Form("unknown"), note: str = Form("")):
        """Build a new voice bank from an audiobook's recordings: uploaded files, or a folder of audio files on this
        machine. With neither, the unfinished build of this name is continued. Poll GET /api/banks/build. basis and note:
        on what basis its voices are used (the narrator's voice is the narrator's), kept with each voice when it is built;
        a build continued without them keeps what it was started with."""
        check_basis(basis, note)
        idle_or_409()
        name = name.strip()
        if not banks.valid_name(name) or name in banks.names(P):
            raise HTTPException(400, "choose a new name for the bank: 1-40 letters, digits, spaces, dots, dashes or underscores")
        files = [f for f in files if f.filename]
        sources = []
        if folder.strip():
            src = os.path.expanduser(folder.strip())
            if not os.path.isdir(src):
                raise HTTPException(400, f"no such folder: {src}")
            sources = [src]
        elif files:
            uploads = os.path.join(P, "studio/builds", name, "uploaded")  # inside the build's scratch folder: gone when the bank exists
            shutil.rmtree(uploads, ignore_errors=True)
            os.makedirs(uploads)
            for f in files:
                with open(os.path.join(uploads, re.sub(r"[^\w. -]", "_", os.path.basename(f.filename)).strip() or "audio"), "wb") as out:
                    shutil.copyfileobj(f.file, out)
            sources = [uploads]
        elif name not in unfinished_builds():
            raise HTTPException(400, "choose the audiobook's audio files, or give a folder of them")
        elif os.path.isdir(os.path.join(P, "studio/builds", name, "uploaded")):
            sources = [os.path.join(P, "studio/builds", name, "uploaded")]  # continuing: the files uploaded when it was started
        run, more = building("buildbank", bank_builder)
        said = os.path.join(P, "studio/builds", f"{name}.rights.json")  # beside its scratch folder: a continued build keeps it
        if basis != "unknown" or note.strip():
            os.makedirs(os.path.dirname(said), exist_ok=True)
            with open(said, "w", encoding="utf-8") as f:
                json.dump({"basis": basis, "note": note}, f, ensure_ascii=False)
        kept = read_json(said, {})
        engine.unload()  # the build uses the GPU (speech recognition, music removal) and the LLM
        editor.unload()
        bank_build.clear()
        bank_build.update(name=name, state="running", stage="starting", frac=0.0, msg="", log=[], started=time.time(),
                          basis=kept.get("basis", "unknown"), note=kept.get("note", ""))
        threading.Thread(target=run_bank_build, args=([*run, f"--name={name}", *sources], more), daemon=True).start()
        return {"ok": True, "build": bank_build_status()}

    @app.get("/api/banks/build")
    def get_bank_build():
        return bank_build_status()

    @app.post("/api/banks/build/cancel")
    def cancel_bank_build():
        """Stop the bank being built. What it finished is kept, so the build can be continued later."""
        return {"ok": True, "cancelled": jobs.stop_bank_build()}

    @app.delete("/api/banks/build/{name}")
    def discard_bank_build(name: str):
        """Delete what an unfinished bank build left (uploaded files, transcripts, cleaned audio)."""
        if name not in unfinished_builds():
            raise HTTPException(404, "no unfinished build of that name")
        shutil.rmtree(os.path.join(P, "studio/builds", name), ignore_errors=True)
        with contextlib.suppress(FileNotFoundError):
            os.remove(os.path.join(P, "studio/builds", f"{name}.rights.json"))
        if bank_build.get("name") == name:
            bank_build.clear()
        return {"ok": True, "unfinished": unfinished_builds()}

    return design_voice, upload_status
