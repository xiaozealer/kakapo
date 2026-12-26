"""Bind a reviewed book workflow to one Studio queue job. No worker receives book or filesystem access here."""
from __future__ import annotations

from kakapo import book_project, books
from kakapo.project.store import LOCKED

from . import chapter_review
from .assistant_book_edit import Bound, digest
from .book_scope import Scope
from .conversation import score, score_edit, score_scene
from .conversation.director import Director
from .conversation.score_request import Intent
from .narration import TakeChanged


class Production:
    def __init__(self, studio, choice):
        self.studio, self.choice = studio, choice
        self.workflow = studio.workflow
        plugin = self.workflow.plans.registry.get(choice.id)
        recipe = plugin.manifest.book_workflow if plugin else None
        if not recipe or not set(choice.layers) <= set(recipe.layers) or len(set(choice.layers)) != len(choice.layers):
            raise ValueError("Choose an available book workflow and its layers.")
        self.preview = choice.preview
        self.steps = [step for step in recipe.steps if not (self.preview and step == "export")]
        self.limit = recipe.preview_lines if choice.preview else None
        self.brief = choice.brief
        self.intent = Intent("create", tuple(choice.layers), spatial=recipe.place_voices, sparse=recipe.sparse_music,
                             level=-4. if recipe.soft_backing else 0., explicit_music="music" in choice.layers)
        self.direction_key = self._identity()

    def settings(self):
        return self.choice.model_dump()

    def _identity(self):
        if "generate" not in self.steps:
            return None
        engine = self.workflow.engine
        facts = engine.speech.facts()
        return digest([self.choice.id, self.brief, facts.get("plugin"), facts.get("direct"), getattr(engine, "version", None)])

    def check(self, bid, n):
        """Reject protected work before splitting, casting or generating a single line."""
        if self._identity() != self.direction_key:
            raise ValueError("The selected speech model changed. Review the workflow again.")
        shelf = self.workflow.shelf
        with shelf.lock, shelf.chapters.store.lock:
            book = shelf.get(bid)
            chapter = shelf.chapter(book, n)
            if not chapter.get("include") or any(x.get("locked") or x.get("approved") for x in (book, chapter)):
                raise ValueError("Choose included, unlocked chapters.")
            state, project = shelf._state_and_project(bid, n)
            if project:
                if any(t.solo for t in project.tracks):
                    raise ValueError("Turn off saved solo tracks before producing this chapter.")
                track = book_project.narration_track(project)
                if (not track or len(track.clips) != len(state["lines"]) or project.extra.get(LOCKED) or project.extra.get("approved") or track.extra.get("approved")
                        or track.extra.get(LOCKED) not in (book_project.OWN_LOCKED, book_project.NARRATION_LOCKED)
                        or any(chapter_review.disposition(project, clip, line)
                               for clip, line in zip(book_project.narration_clips(project), state["lines"], strict=True))):
                    raise ValueError("This chapter has protected lines. Review them before running a workflow.")

    def score(self, bid, n, cancel, update):
        try:
            return self._stage(bid, n, cancel, update)
        except TakeChanged:
            raise ValueError("The chapter or a recording changed. Review it and run the workflow again.") from None

    def _stage(self, bid, n, cancel, update):
        self.check(bid, n)
        request = Scope.of({"book": bid, "chapter": n, "lang": self.choice.lang}, "score", args={"chapter": n})
        bound = Bound(self.studio, request, running_job=True)
        if self.preview:
            request.first_line, request.last_line = 1, min(self.limit, len(bound.chapters[0].lines))
        scenes, skipped = score_scene.passages(bound)
        if not scenes:
            raise ValueError("No playable passage. Check the recorded lines and their durations.")
        director = Director()

        def analyze(scene, layers):
            return scene.score(director, bound.book, layers, force_music=self.intent.force_music, production_brief=self.brief)

        def progress(i, total):
            update(done=i, total=total, message=f"scoring passage {i + 1} of {total}")

        try:
            stages, details, kept, fallback = score.stage(
                bound, scenes, self.intent, analyze, scenes[0].view(bound), None, cancel, progress=progress)
            change = stages[n]
            report = dict(chapter=n, passages=len(scenes), added=len(change.touched), kept=kept,
                          skipped=skipped, fallback=fallback, details=details[:24])
            if self.preview:
                _, _, audio = change.audition(bound, ())
                report["audio"] = audio
                bound.check()
            if cancel.is_set():
                raise books.Paused()
            if not self.preview and change.has_changes():
                score_edit.commit(bound, stages, bound.version)
            return report
        except Exception:
            if cancel.is_set():
                raise books.Paused() from None
            raise
