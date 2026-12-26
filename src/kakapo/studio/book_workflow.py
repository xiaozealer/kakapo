"""Connect the book runner to Studio services without HTTP request or response objects."""
import os
import re
import threading

from kakapo import books, director, script
from kakapo.studio.narration import line_request
from kakapo.studio.voice_jobs import breeze_ready


def casting_of(book):
    """A book's casting (books.py): its own, else "fit" where voices can be designed, else "recorded"."""
    return book.get("casting") or ("fit" if breeze_ready() else "recorded")


class BookWorkflow:
    """One chapter pipeline for automatic book jobs and the interactive chapter editor.

    The runner owns the queue. Line checks and export also serve manual edits, with the
    same checker, project store and feedback record as background generation.
    """

    def __init__(self, shelf, engine, plans, narration, voice_jobs, takes, *, checker, ensure_llm, story_of, batch_now, levels):
        self.shelf = shelf
        self.engine = engine
        self.plans = plans
        self.narration = narration
        self.voice_jobs = voice_jobs
        self.takes = takes
        self.checker = checker
        self.checker_lock = threading.Lock()
        self.ensure_llm = ensure_llm
        self.story_of = story_of
        self.levels = levels
        self.runner = books.Runner(
            shelf, self.split, narration.book_line, line_request, voices=lambda: list(engine.bank), narrator=engine.narrator,
            cast=self.cast, check=self.check if checker else None, export=self.export_book, direct_chapter=self.direct,
            speak_many=narration.book_batch, batch=batch_now, design=self.design, casting=casting_of,
            log=lambda m: print(m, flush=True))
        self.checks = books.LineChecks(shelf, self.check, log=lambda m: print(m, flush=True)) if checker else None

    def close(self):
        """Stop scheduling new checks and let the current one finish before the host stops its pool."""
        self.runner.pause(stop_line=True)
        if self.checks:
            self.checks.close()
        with self.checker_lock:
            self.checker = None

    def checking(self, bid, n):
        # Personal chapters never implicitly start a speech recogniser.
        return self.checks.ask(bid, n) if self.checks and bid != books.OWN else 0

    def save_chapter(self, bid, n, edits, text=None):
        """Validate the whole edit before changing the source text, title or cast.

        Saving an older chapter must not undo a later casting decision. Only a
        change from this chapter's previous voice can replace a known voice.
        """
        lines = []
        for edit in edits:
            try:
                req = line_request(edit)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"a line's request is not valid: {exc}") from exc
            lines.append({**edit, "req": req, "key": books.line_key(req)})

        shelf = self.shelf
        voices, narr = set(self.engine.bank), self.engine.narrator()
        current = books.chapter_voices(lines, voices, narr)
        own = None
        with shelf.lock:
            before = books.chapter_voices(shelf.state(bid, n)["lines"], voices, narr)
            if bid == books.OWN and text is not None:
                first = lines[0].get("text") if lines else ""
                own = shelf.own_text(n, text[:200_000], first or "")
            snapshot = shelf.save_lines(bid, n, lines)
            known = shelf.get(bid)["characters"]
            changed = {c: v for c, v in current.items()
                       if v and known.get(c) != v and (known.get(c) not in voices or (c in before and before[c] != v))}
            if changed:
                known = shelf.update(bid, characters=changed)["characters"]
        result = {"keys": [x["key"] for x in lines], "ids": [x["id"] for x in snapshot["lines"]], "progress": shelf.progress(bid, n),
                  "characters": known, "checking": self.checking(bid, n)}
        if own:
            result["chapter"] = own
        return result

    def split(self, text, known, partial, on_chunk, before=""):
        if not self.engine.bank:
            raise RuntimeError("this voice bank has no voices yet: add one first")
        return script.split_text(text, self.engine.bank, ensure_llm=self.ensure_llm, alias=self.engine.aliases(),
                                 log=lambda m: print("book:", m, flush=True),
                                 narrator=self.engine.narrator(), known=known, partial=partial, on_chunk=on_chunk, strict=True, before=before)

    def direct(self, lines, nums, should_stop, bid=None, chapter=None, brief=""):
        """The director on one passage of a chapter, for a book job: as /api/direct with the mode the speech model takes
        (its facts' `direct`: words, a real clip's delivery, or a mood by name). {} without asking the chat model when the
        speech model takes none of them: the lines are made as they are. None when there is no chat model. brief: how the
        user wants the whole performance to feel."""
        fx = self.engine.speech.facts()
        mode = fx["direct"]
        if not mode:
            return {}
        if not self.ensure_llm():
            return None
        story = self.story_of(lines)
        if bid and bid != books.OWN:
            from kakapo.book_memory import context
            story = context(story, self.shelf.get(bid), chapter, [lines[i - 1] for i in nums])
        return director.direct(lines, [nums], self.engine.bank, log=lambda m: print("book: direct:", m, flush=True), should_stop=should_stop,
                               mode=mode, story=story, sounds=None if mode == "clips" else director.sounds_for(fx["sounds"]), facts=fx, brief=brief)

    def fit(self, bid, names, mode, design_lines=None):
        """casting.cast's fit arguments for a book: what the whole book says of each character, their lines in it, and
        the voices of its other main characters."""
        from kakapo.casting import design
        from kakapo.casting.cast import MAIN_LINES

        counts = self.shelf.character_counts(bid)
        chars = self.shelf.get(bid).get("characters", {})
        evidence = {}
        for c in names:
            own, mentions = design.book_evidence(self.shelf, bid, c)
            evidence[c] = ([x["text"] for x in own], mentions)
        reserved = {v for c, v in chars.items() if counts.get(c, 0) >= MAIN_LINES and c not in names}
        can = breeze_ready()
        return {"rules": True, "design": ("always" if mode == "design" else True) if can else False, "evidence": evidence, "counts": dict(counts),
                "reserved": reserved, "design_lines": design_lines}

    def cast(self, lines, names, have, book=None, design_lines=None):
        """The characters new to the book (names) get a voice; have: the voices of the book's other characters, which
        are left as they are (the bank's saved choices, made for other texts, are not used for a book). With the book's
        casting "fit" or "design", a character no voice fits comes back as a request to design one ({design, profile, note}),
        unless they have fewer than design_lines lines in the book: then they get the closest voice."""
        if not self.ensure_llm():
            return {}
        mode = casting_of(self.shelf.get(book)) if book else "recorded"
        requests = {}
        info, _ = script.cast_unknown(lines, self.engine.bank, self.engine.card_files(), None, log=lambda m: print("book:", m, flush=True),
                                      narrator=self.engine.narrator(), only=names, have=have, book=book,
                                      fit=self.fit(book, names, mode, design_lines) if mode != "recorded" else None, requests=requests)
        return {**{c: m["voice"] for c, m in info.items()}, **{c: {k: m.get(k) for k in ("design", "profile", "note")} for c, m in requests.items()}}

    def design_specs(self, bid, requests):
        """The voices to design for a book's requests ({character: {design, profile}}): a voice of their own for a main
        character (described by the chat model), the shared extra of their gender and age for a minor one (only once, and
        not when the bank has it). Returns (specs, {character: extra voice name})."""
        from kakapo.casting import design
        from kakapo.casting.cast import MAIN_LINES

        book, counts = self.shelf.get(bid), self.shelf.character_counts(bid)
        mains = [v for c, v in book.get("characters", {}).items() if counts.get(c, 0) >= MAIN_LINES]
        specs, extras = [], {}
        for c, r in requests.items():
            prof = r.get("profile") or {}
            own, mentions = design.book_evidence(self.shelf, bid, c)
            lang = design.lang_of([x["text"] for x in own] + mentions[:10])
            if r.get("design") == "extra":
                name = design.extra_name(prof.get("gender"), prof.get("age"), lang)
                extras[c] = name
                if name not in self.engine.bank and all(sp.get("name") != name for sp in specs):  # (a character's spec has no name)
                    p = {"gender": prof.get("gender", "不明"), "age": prof.get("age", "不明")}
                    specs.append({"character": name, "name": name, "extra": True, "profile": p, "description": design.template(p, lang),
                                  "lines": [], "lang": lang, "book": None, "avoid": mains})
                continue
            desc = design.describe(c, prof, [x["text"] for x in own], lang) if self.ensure_llm() else design.template(prof, lang)
            specs.append({"character": c, "description": desc, "profile": prof, "lines": own, "lang": lang, "moods": design.moods_of(own) if own else None,
                          "book": bid, "title": book["title"], "avoid": mains})
        return specs, extras

    def design(self, bid, requests, progress, should_stop):
        """Runner's design: the requested voices designed, each the voice of its character in the book ({character: voice})."""
        specs, extras = self.design_specs(bid, requests)
        st = {"stage": "designing", "frac": 0.0, "msg": "", "log": []}
        out = {}
        if specs:
            done = threading.Event()

            def report():
                while not done.wait(1.0):
                    progress(int(st.get("frac", 0) * len(specs)), f"{st.get('stage', '')}: {st.get('msg', '')}"[:200])
            threading.Thread(target=report, daemon=True).start()
            try:
                res = self.voice_jobs.run_design(specs, st, should_stop)
            finally:
                done.set()
            for v in res.get("voices", []):
                if v.get("voice"):
                    out[v["character"]] = v["voice"]
                else:
                    print(f"book: design of {v.get('character')} failed: {v.get('error')}", flush=True)
        voices = set(self.engine.bank)
        out.update({c: name for c, name in extras.items() if name in voices})
        return {c: v for c, v in out.items() if c in requests}

    def check(self, path, text):
        if self.checker is None:
            return None
        from kakapo.speech_models import extra_heard, han, sound_error_rate
        from kakapo.tts import lexicon

        if len(han(text)) < 0.5 * len(re.sub(r"[\W_]", "", text)):  # the recogniser is Mandarin: other languages are not checked
            return None
        with self.checker_lock:
            # A queued check can have passed the fast path while the app was closing.
            checker = self.checker
            if checker is None:
                return None
            heard = checker.transcribe(os.path.join(self.engine.root, path))
        said = lexicon.spoken(text, getattr(self.engine, "lexicon_path", None))
        # by sound: homophones and numbers in digits are not errors. extra: syllables in a row that the text does not have
        check = {"cer": round(sound_error_rate(said, heard), 3), "heard": heard, "extra": extra_heard(said, heard)}
        self.takes.heard(path, check)
        return check

    def export_book(self, book, n, files=None, voices=None):  # the book job's Export step (books.Runner), which names the lines it made
        return self.export_chapter(book["id"], n, "book")["path"]

    def export_chapter(self, bid, n, by="page", *, mix="current"):
        """The chapter's MP3 (chapter_strip.export_chapter): the narration, with the chapter's own tracks mixed under it
        when they hold anything. The book job's Export step, the chapter's Export and Export Again all make it here, so
        the book has one current mix. An explicit narration copy is kept separately."""
        from kakapo.studio import chapter_strip

        r = chapter_strip.export_chapter(self.engine.root, bid, n, self.plans.store, self.engine.pace, self.engine.cache, self.levels, self.plans.registry.plugins(),
                                         log=lambda m: print(f"chapter export: {m}", flush=True), mix=mix)
        self.takes.kept(r["takes"], by, "chapter", r["title"], bid, r["chapter"])
        return r
