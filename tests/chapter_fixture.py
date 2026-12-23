"""Disposable chapters with audible takes shared by the Review and Assistant API tests."""

from types import SimpleNamespace

import numpy as np
import soundfile as sf

from kakapo import books
from kakapo.studio.narration import line_request


def make_studio(tmp_path):
    shelf = books.Shelf(tmp_path)
    path = tmp_path / "story.md"
    path.write_text("# The first room\n\nWords.\n\n# The second room\n\nMore words.\n", encoding="utf-8")
    bid = shelf.add(path, "story.md")["id"]
    assert len(shelf.get(bid)["chapters"]) == 2
    cache = tmp_path / "studio/cache"
    cache.mkdir(parents=True)
    engine = SimpleNamespace(root=tmp_path, cache=cache, bank={"Host": [], "Guest": []}, narrator=lambda: "Host",
                             bank_name="tests", pace={"gap_same": .2, "gap_change": .45},
                             speech=SimpleNamespace(facts=lambda: {"speed": True}))
    runner = SimpleNamespace(uses=lambda *a, **kw: False)
    workflow = SimpleNamespace(engine=engine, shelf=shelf, plans=SimpleNamespace(store=shelf.chapters.store), runner=runner)
    app = SimpleNamespace(workflow=workflow, url_of=lambda p: "/audio?path=" + str(p),
                          context=dict(book=bid, chapter=1, line=2, workspace="script", lang="en"))
    for n in (1, 2):
        lines = []
        for i, (speaker, text) in enumerate([
            ("NARRATOR", f"At the orchard, the wind rose. {n}"),
            ("Nia", f"Is anyone here? {n}"),
            ("NARRATOR", f"The station was deserted. {n}"),
            ("Teo", f"Please open the gate. {n}"),
        ]):
            # The narrator and one character intentionally share an actor.
            line = dict(text=text, label=speaker, voice="Guest" if speaker == "Teo" else "Host")
            req = line_request(line)
            name = f"studio/cache/sp_sample_{n}_{i}.wav"
            time = np.arange(48000) / 24000
            sf.write(tmp_path / name, .12 * np.sin(2 * np.pi * (150 + n * 30 + 5 * i) * time), 24000)
            lines.append(dict(line, req=req, key=books.line_key(req), res=dict(path=name, dur=2, ref_id="r")))
        shelf.save_lines(bid, n, lines)
    return app


def rows(studio, n=1):
    return studio.workflow.shelf.view(studio.context["book"], n)[0]


def measured(card):
    """The level each new clip was given against the measured narration, by chapter and clip."""
    return {(s["chapter"], s["id"]): next((c["to"] for c in s["controls"] if c["field"] == "gain_db"), 0)
            for s in card["subjects"] if s["kind"] == "clip"}
