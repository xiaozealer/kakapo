"""The timeline strip under a chapter's lines (studio/chapter_strip.py): the layout against the chapter export's own
joining, the companion project that holds the chapter's Music and Sounds tracks, and the chapter's MP3 with and without
them, through the studio's routes."""
import io
import json
import os
import unittest

import numpy as np
import soundfile as sf

from kakapo import book_project, feedback
from tests.helpers import speech_engine
from tests.test_book_bridge import BID, HAVE_FFMPEG, HAVE_WEB, LINES, PACE, SR, BuiltBook, concat_list_audio, own_lines, tone, tree_hashes


def read_json(case, rel):
    with open(os.path.join(case.ws, rel), encoding="utf-8") as f:
        return json.load(f)


def fill_line_3(case):
    """Give line 3 (the one without audio) its audio, so the whole chapter can be exported."""
    rel = "studio/cache/line3.wav"
    tone(os.path.join(case.ws, rel), LINES[2]["secs"], LINES[2]["amp"], 660.0)
    st = read_json(case, f"studio/books/{BID}/state/1.json")
    st["results"]["k000000000000003"] = {"path": rel, "dur": LINES[2]["secs"], "secs": 0.5, "ref_id": "Ann-1"}
    case.write_json(f"studio/books/{BID}/state/1.json", st)


def made_again(case, i):
    """Line i of chapter 1 kept as made again into its cache file (as books.Runner keeps a made line): the file is its
    new take."""
    from kakapo import books

    shelf = books.Shelf(case.ws)
    st = shelf.state(BID, 1)
    k = f"k{i:015d}"
    st["results"][k] = {**st["results"][k], "path": f"studio/cache/line{i}.wav"}
    shelf.put_state(BID, 1, st)


@unittest.skipUnless(HAVE_FFMPEG, "needs ffmpeg")
class LayoutTest(BuiltBook):
    def test_a_missing_line_is_estimated_and_the_rest_sit_where_the_export_puts_them(self):
        from kakapo import books
        from kakapo.studio import chapter_strip
        from kakapo.tts import joining

        chapter_strip.chapter_layout(self.ws, BID, 1, PACE)  # the state file the fixture wrote is brought in, once
        before = tree_hashes(os.path.join(self.ws, "studio/books"))
        out = chapter_strip.chapter_layout(self.ws, BID, 1, PACE)
        L = out["lines"]
        self.assertEqual(out["sample_rate"], SR)
        self.assertEqual([x["n"] for x in L], [1, 2, 3, 4, 5])
        self.assertEqual([x["audio"] for x in L], [True, True, False, True, True])
        self.assertEqual([x["estimated"] for x in L], [False, False, True, False, False])
        self.assertTrue(out["estimated"])
        self.assertEqual([x["path"] for x in L], ["studio/cache/line1.wav", "studio/cache/line2.wav", None, "studio/cache/line4.wav",
                                                  "studio/cache/line5.wav"], "the page finds a line's level by its file")
        self.assertEqual([x["speaker"] for x in L], ["NARRATOR", "Giant", "NARRATOR", "NARRATOR", "Giant"])
        # the missing line: the studio's estimate from its characters (an English book: 14 a second)
        chars = len(LINES[2]["text"].replace(" ", ""))
        self.assertAlmostEqual(L[2]["dur_s"], books.audio_minutes(chars, False) * 60, places=5)
        for x, want in zip(L, LINES):
            if x["audio"]:
                self.assertAlmostEqual(x["dur_s"], want["secs"], places=5)
        # the pauses: the export's, from every line's voice, in whole samples
        gaps = [int(SR * g) / SR for g in joining.line_gaps([x["voice"] for x in LINES], PACE)]
        self.assertEqual([x["gap_s"] for x in L], [0.0] + [round(g, 6) for g in gaps])
        t = 0.0
        for i, x in enumerate(L):
            t += x["gap_s"]
            self.assertAlmostEqual(x["start_s"], t, places=5)
            t += x["dur_s"]
        self.assertAlmostEqual(out["duration_s"], t, places=5)
        # the levels: the export's, over the lines that have audio
        files = [os.path.join(self.ws, f"studio/cache/line{i}.wav") for i in (1, 2, 4, 5)]
        want = joining.level_gains(files, [0.0, 3.0, 0.0, -2.0])
        self.assertEqual([x["gain_db"] for x in L if x["audio"]], want)
        self.assertEqual(L[2]["gain_db"], 0.0)
        # the whole chapter's: from the loudness of its levelled lines to the export's
        self.assertEqual(out["level_db"], round(joining.TARGET_LUFS - joining.joined_lufs(files, want), 1))
        self.assertEqual(chapter_strip.layout(self.ws, [{"text": "Only one", "voice": "Ann"}], PACE)["level_db"], 0.0, "nothing to measure")
        self.assertEqual(tree_hashes(os.path.join(self.ws, "studio/books")), before, "the chapter is only read")

    def test_with_every_line_made_each_start_is_where_the_joined_audio_has_it(self):
        from kakapo import exports
        from kakapo.studio import chapter_strip
        from kakapo.tts import joining

        fill_line_3(self)
        out = chapter_strip.chapter_layout(self.ws, BID, 1, PACE)
        self.assertFalse(out["estimated"])
        files = [os.path.join(self.ws, f"studio/cache/line{i}.wav") for i in range(1, 6)]
        voices = [x["voice"] for x in LINES]
        gaps = joining.line_gaps(voices, PACE)
        gains = joining.level_gains(files, [0.0, 3.0, 0.0, 0.0, -2.0])
        lst = joining.write_concat_list(files, gaps, os.path.join(self.cache, "x.txt"), self.cache, gains)
        joined = concat_list_audio(lst)
        self.assertEqual(round(out["duration_s"] * SR), len(joined), "the strip is as long as the joined chapter, to the sample")
        # each line's tone begins at its start: the sample before is silence, the one after is not
        for x in out["lines"]:
            k = round(x["start_s"] * SR)
            if k:
                self.assertEqual(float(np.abs(joined[k - 1])), 0.0)
            self.assertGreater(float(np.abs(joined[k:k + 40]).max()), 0.0)
        starts = exports.line_starts(files, gaps, [{"text": x["text"]} for x in LINES])
        for a, b in zip(out["lines"], starts):  # the Exports view's "Edit this line" times
            self.assertAlmostEqual(a["start_s"], b["start"], delta=0.01)

    def test_lines_played_at_their_level_are_as_loud_as_the_export(self):
        """The page plays each line at gain_db + level_db. Lines as long as spoken ones (a few seconds, a syllable's
        rhythm, voices recorded at different levels): the chapter heard is at the export's loudness, and within what the
        export's own levelling lands from it (loudnorm is within about 0.7 LU of its target). On 13 real lines of a
        throwaway book, 35 s: -20.3 LUFS played and exported."""
        from kakapo.studio import chapter_strip
        from kakapo.tts import joining

        rng = np.random.default_rng(7)
        lines = []
        for i, (secs, amp, voice) in enumerate([(6.0, 0.015, "Ann"), (4.5, 0.09, "Bob"), (7.0, 0.025, "Ann"), (5.0, 0.06, "Bob")]):
            t = np.arange(int(secs * SR)) / SR
            x = amp * rng.standard_normal(len(t)) * (0.55 + 0.45 * np.sin(2 * np.pi * 4 * t))  # noise at four syllables a second, quieter than the export
            rel = f"studio/cache/spoken{i}.wav"
            sf.write(os.path.join(self.ws, rel), x.astype(np.float32), SR, subtype="PCM_16")
            lines.append({"text": f"line {i}", "voice": voice, "res": {"path": rel}})
        out = chapter_strip.layout(self.ws, lines, PACE)
        files = [os.path.join(self.ws, x["res"]["path"]) for x in lines]
        gains = [x["gain_db"] for x in out["lines"]]
        self.assertNotEqual(out["level_db"], 0.0)
        heard = np.zeros(round(out["duration_s"] * SR), np.float32)
        for x, f in zip(out["lines"], files):
            a, _ = sf.read(f, dtype="float32")
            k = round(x["start_s"] * SR)
            heard[k:k + len(a)] = a * 10 ** ((x["gain_db"] + out["level_db"]) / 20)
        played = os.path.join(self.cache, "played.wav")
        sf.write(played, heard, SR)
        lst = joining.write_concat_list(files, joining.line_gaps([x["voice"] for x in lines], PACE), os.path.join(self.cache, "y.txt"), self.cache, gains)
        exported = os.path.join(self.cache, "exported.wav")
        joining.join(lst, ["-ac", "1", "-c:a", "pcm_f32le", exported], f"loudnorm=I={joining.TARGET_LUFS:g}:TP=-3:LRA=11", SR)
        self.assertAlmostEqual(joining.lufs(played), joining.TARGET_LUFS, delta=0.3)
        self.assertAlmostEqual(joining.lufs(played), joining.lufs(exported), delta=1.0)
        unlevelled = os.path.join(self.cache, "unlevelled.wav")
        sf.write(unlevelled, heard * 10 ** (-out["level_db"] / 20), SR)
        self.assertGreater(abs(joining.lufs(unlevelled) - joining.lufs(exported)), 2.0, "without level_db it would not be")

    def test_your_own_chapter_has_the_same_layout_from_the_lines_the_page_sends(self):
        from kakapo.studio import chapter_strip

        own = chapter_strip.layout(self.ws, own_lines(self.ws), PACE)
        book = chapter_strip.chapter_layout(self.ws, BID, 1, PACE)
        for a, b in zip(own["lines"], book["lines"]):
            self.assertEqual({k: a[k] for k in ("audio", "start_s", "dur_s", "gap_s", "gain_db")},
                             {k: b[k] for k in ("audio", "start_s", "dur_s", "gap_s", "gain_db")})
        lines = own_lines(self.ws)
        lines[0]["res"]["path"] = "../../" + lines[0]["res"]["path"]
        self.assertFalse(chapter_strip.layout(self.ws, lines, PACE)["lines"][0]["audio"], "audio outside the workspace is not read")


class CompanionTest(BuiltBook):
    def test_it_is_made_once_and_found_again_and_not_listed_among_projects(self):
        from kakapo.studio import chapter_strip

        self.assertEqual(chapter_strip.companion(self.store, BID, 1, "x"), (None, False))
        p, made = chapter_strip.companion(self.store, BID, 1, "The Selfish Giant · The Garden", create=True, music="音乐", sounds="音效")
        self.assertTrue(made)
        self.assertEqual((p.kind, p.extra["link"]), ("chapter", {"book": BID, "chapter": 1}))
        self.assertEqual([(t.name, t.kind, t.layout) for t in p.tracks], [("音乐", "music", "anchored"), ("音效", "effects", "anchored")])
        self.assertEqual(p.clips, {})
        again, made = chapter_strip.companion(self.store, BID, 1, "other", create=True)
        self.assertEqual((again.id, made), (p.id, False))
        other, _ = chapter_strip.companion(self.store, BID, 2, "two", create=True)
        self.assertNotEqual(other.id, p.id)
        self.assertEqual(chapter_strip.find_companion(self.store, BID, 1).id, p.id)
        self.assertEqual(len(self.store.list()), 2)
        self.store.delete_track(p.id, p.tracks[0].id)  # its tracks go; the chapter does not notice
        self.assertEqual(len(read_json(self, f"studio/books/{BID}/state/1.json")["lines"]), 5)


@unittest.skipUnless(HAVE_FFMPEG, "needs ffmpeg")
class FollowTest(BuiltBook):
    """A clip of the chapter's Music and Sounds stays with the line it was placed under: the project anchors it after
    that line's narration clip (store.ANCHOR_TRACK)."""

    def setUp(self):
        super().setUp()
        from kakapo.studio import chapter_strip

        self.cs = chapter_strip
        self.p, _ = chapter_strip.companion(self.store, BID, 1, "x", create=True)
        self.music = self.p.tracks[0].id

    def lay(self):
        return self.cs.chapter_layout(self.ws, BID, 1, PACE, self.store)

    def start(self, clip):
        return self.store.times(self.store.load(self.p.id))[clip.id][0]

    def anchor(self, clip):
        """The line (its number) a clip is placed under, and how far after its start."""
        p = self.store.load(self.p.id)
        c = p.clips[clip.id]
        return p.clips[c.placement["anchor"]].payload["source"]["line"], c.placement["offset_s"]

    def test_a_clip_moves_by_as_much_as_its_line_and_one_before_the_change_stays(self):
        L = self.lay()["lines"]
        _, early = self.store.add_clip(self.p.id, self.music, name="early", start_s=0.3)  # under line 1
        _, late = self.store.add_clip(self.p.id, self.music, name="late", start_s=L[3]["start_s"] + 0.25)  # under line 4
        self.assertEqual(self.anchor(early), (1, 0.3))
        line, offset = self.anchor(late)
        self.assertEqual(line, 4)
        self.assertAlmostEqual(offset, 0.25, places=5)
        self.assertAlmostEqual(self.start(late), L[3]["start_s"] + 0.25, places=5, msg="the project has the lines where the strip has them")
        tone(os.path.join(self.ws, "studio/cache/line2.wav"), 2.0, 0.2, 440.0)  # line 2 made again: 1.2 s longer
        made_again(self, 2)
        new = self.lay()["lines"]
        self.assertAlmostEqual(new[3]["start_s"] - L[3]["start_s"], 1.2, places=3)
        self.assertAlmostEqual(self.start(late), new[3]["start_s"] + 0.25, places=5)
        self.assertEqual(self.start(early), 0.3)
        seen = {late.id: self.start(late), early.id: 0.3}
        self.assertEqual(self.cs.follow(self.store, BID, 1, seen), 0, "where the page has them")
        self.assertEqual(self.cs.follow(self.store, BID, 1, {**seen, late.id: L[3]["start_s"] + 0.25}), 1, "the page is told one moved")

    def test_a_line_without_audio_is_as_long_as_the_strip_draws_it(self):
        L = self.lay()["lines"]
        self.assertTrue(L[2]["estimated"])
        _, c = self.store.add_clip(self.p.id, self.music, name="bed", start_s=L[4]["start_s"] + 0.1)  # under line 5, after line 3
        self.assertAlmostEqual(self.start(c), L[4]["start_s"] + 0.1, places=5)
        fill_line_3(self)  # line 3 gets its audio, longer or shorter than estimated
        new = self.lay()["lines"]
        self.assertNotAlmostEqual(new[4]["start_s"], L[4]["start_s"], places=2)
        self.assertAlmostEqual(self.start(c), new[4]["start_s"] + 0.1, places=5)

    def test_a_clip_moved_by_hand_follows_the_line_it_is_under_from_then_on(self):
        L = self.lay()["lines"]
        _, c = self.store.add_clip(self.p.id, self.music, name="bed", start_s=L[3]["start_s"] + 0.25)
        self.store.move_clip(self.p.id, c.id, start_s=L[1]["start_s"] + 0.1)  # dragged under line 2
        self.assertEqual(self.anchor(c)[0], 2)
        fill_line_3(self)  # line 3 gets its audio: line 4 starts somewhere else, line 2 does not
        self.assertNotAlmostEqual(self.lay()["lines"][3]["start_s"], L[3]["start_s"], places=2)
        self.assertAlmostEqual(self.start(c), L[1]["start_s"] + 0.1, places=5)
        _, before = self.store.add_clip(self.p.id, self.music, name="intro", start_s=0.0)
        self.store.move_clip(self.p.id, before.id, start_s=0.0)
        self.assertEqual(self.anchor(before), (1, 0.0))

    def test_its_line_removed_it_stays_where_it_was_under_the_line_there_now(self):
        from kakapo import books

        L = self.lay()["lines"]
        _, c = self.store.add_clip(self.p.id, self.music, name="bed", start_s=L[3]["start_s"] + 0.25)  # under line 4
        shelf = books.Shelf(self.ws)
        st = shelf.state(BID, 1)
        del st["lines"][3]  # line 4 is removed
        shelf.put_state(BID, 1, st)
        new = self.lay()["lines"]
        self.assertAlmostEqual(self.start(c), L[3]["start_s"] + 0.25, places=5)
        there = max(x["n"] for x in new if x["start_s"] <= L[3]["start_s"] + 0.25 + 1e-4)
        self.assertEqual(self.anchor(c)[0], there, "under the line there now")
        self.assertEqual(new[there - 1]["text"], LINES[4]["text"], "(line 5 moved up into its place)")
        p = self.store.load(self.p.id)
        self.assertNotIn("follow", p.extra)

    def test_a_project_with_the_old_notes_is_anchored_where_its_clips_are(self):
        L = self.lay()["lines"]
        _, c = self.store.add_clip(self.p.id, self.music, name="bed", start_s=L[3]["start_s"] + 0.25)
        with self.store.lock:  # as an earlier studio left it: no anchor, its notes of the lines
            p = self.store.load(self.p.id)
            p.extra.pop("anchor_track")
            p.extra["follow"] = {c.id: {"n": 4, "text": "x", "offset_s": 0.25, "at_s": L[3]["start_s"] + 0.25}}
            p.clips[c.id].placement = {"start_s": L[3]["start_s"] + 0.25}
            self.store.save(p)
        self.lay()
        p = self.store.load(self.p.id)
        self.assertNotIn("follow", p.extra)
        self.assertEqual(self.anchor(c)[0], 4)

    def test_a_chapter_without_a_companion_is_left_alone(self):
        self.assertEqual(self.cs.follow(self.store, BID, 2, {"c1": 1.0}), 0)
        _, c = self.store.add_clip(self.p.id, self.music, name="bed", start_s=1.0)
        self.assertEqual(self.cs.follow(self.store, BID, 1, None), 0)
        self.assertEqual(self.start(c), 1.0)


@unittest.skipUnless(HAVE_FFMPEG, "needs ffmpeg")
class NarrationTest(BuiltBook):
    """The chapter's lines as its project's Narration track, kept in step with the book (chapter_strip.narrate)."""

    def setUp(self):
        super().setUp()
        from kakapo.studio import chapter_strip

        self.cs = chapter_strip

    def sync(self, n=1):
        lay = self.cs.chapter_layout(self.ws, BID, n, PACE, self.store)
        p = self.cs.find_companion(self.store, BID, n)
        return lay, p, [p.clips[cid] for cid in self.cs.narration_track(p).clips]

    def state(self):
        return read_json(self, f"studio/books/{BID}/state/1.json")

    def put(self, st):
        self.write_json(f"studio/books/{BID}/state/1.json", st)

    def test_a_line_back_on_its_earlier_audio_plays_that_take(self):
        from kakapo import books

        self.sync()
        shelf = books.Shelf(self.ws)
        st = shelf.state(BID, 1)
        k = "k000000000000001"
        first = st["results"][k]["path"]
        tone(os.path.join(self.ws, "studio/cache/longer1.wav"), 2.5, 0.05, 300.0)
        st["results"][k] = {**st["results"][k], "path": "studio/cache/longer1.wav", "dur": 2.5}
        shelf.put_state(BID, 1, st)
        _, _, clips = self.sync()
        self.assertEqual((len(clips[0].takes), clips[0].chosen), (2, 1))
        st = shelf.state(BID, 1)
        st["results"][k] = {**st["results"][k], "path": first, "dur": 1.0}  # the same request, its first audio again
        shelf.put_state(BID, 1, st)
        _, _, clips = self.sync()
        self.assertEqual((len(clips[0].takes), clips[0].chosen, clips[0].status), (2, 0, "ok"))
        with open(self.artifacts.path(clips[0].take), "rb") as a, open(os.path.join(self.ws, first), "rb") as b:
            self.assertEqual(a.read(), b.read())
        self.assertEqual(books.Shelf(self.ws).state(BID, 1)["results"][k]["path"], first, "and the book reads it back so")
        lay = self.cs.chapter_layout(self.ws, BID, 1, PACE, self.store)
        self.assertAlmostEqual(lay["lines"][0]["dur_s"], 1.0, places=3)

    def test_a_clip_of_the_track_that_is_none_of_its_lines_goes_and_its_audio_is_kept(self):
        """An earlier build could leave clips that say they are the track's but that it does not list: the page drew them
        all at 0 s. The next write drops them, keeping their audio by its request as for a line removed."""
        from kakapo.project.model import Clip

        _, p, clips = self.sync()
        t = self.cs.narration_track(p)
        take = clips[0].take
        stray = Clip(id=p.next_clip_id(), track=t.id, kind="speech", takes=[take],
                     extra={book_project.MADE: {take: {"key": "k-gone", "res": {}, "file": None}}})
        p.clips[stray.id] = stray
        self.store.save(p)
        made_again(self, 2)
        p = self.cs.find_companion(self.store, BID, 1)
        self.assertNotIn(stray.id, p.clips)
        self.assertEqual(sorted(p.clips), sorted(cid for x in p.tracks for cid in x.clips), "every clip is on its track")
        self.assertEqual(p.extra[book_project.KEPT]["k-gone"]["take"], take)

    def test_the_track_is_the_lines_in_order_with_their_audio_pauses_and_levels(self):
        from kakapo.tts import joining

        self.sync()  # the state file the fixture wrote is brought in, once
        before = tree_hashes(os.path.join(self.ws, "studio/books"))
        lay, p, clips = self.sync()
        self.assertEqual(tree_hashes(os.path.join(self.ws, "studio/books")), before, "the book is only read")
        t = self.cs.narration_track(p)
        self.assertEqual((p.kind, p.extra["link"], t.name, t.kind, t.layout), ("chapter", {"book": BID, "chapter": 1}, "Narration", "dialogue", "flow"))
        self.assertTrue(t.extra["hidden"])
        self.assertEqual(p.sample_rate, SR)
        self.assertEqual([c.status for c in clips], ["ok", "ok", "pending", "ok", "ok"])
        self.assertEqual([len(c.takes) for c in clips], [1, 1, 0, 1, 1])
        mirror = self.state()["lines"]
        self.assertEqual(len({x["id"] for x in mirror}), 5, "every line has its own id")
        for i, c in enumerate(clips, 1):
            self.assertEqual(c.payload["source"], {"book": BID, "chapter": 1, "line": i, "id": mirror[i - 1]["id"], "key": f"k{i:015d}"})
            self.assertEqual(c.payload["line"], mirror[i - 1], "the clip holds the line as the book has it")
            self.assertEqual((c.kind, c.payload["text"], c.payload["speaker"]), ("speech", LINES[i - 1]["text"], LINES[i - 1]["label"]))
            if c.takes:
                with open(self.artifacts.path(c.take), "rb") as a, open(os.path.join(self.ws, f"studio/cache/line{i}.wav"), "rb") as b:
                    self.assertEqual(a.read(), b.read(), "its take is the line's audio")
                self.assertEqual(self.artifacts.record(c.take)["origin"], "legacy")
        self.assertEqual(clips[1].payload["direction"]["mood"], "angry")
        gaps = joining.line_gaps([x["voice"] for x in LINES], PACE)
        self.assertEqual([c.placement["gap_s"] for c in clips], [0.0] + gaps, "the pauses the export joins with")
        self.assertEqual([c.gain_db for c in clips], [x["gain_db"] for x in lay["lines"]], "the levels the export gives")
        times = self.store.times(p)
        for c, x in list(zip(clips, lay["lines"]))[:3]:  # where the strip has them (up to the line without audio)
            self.assertAlmostEqual(times[c.id][0], x["start_s"], places=4)
        # the page is not shown it: the chapter has no project for it yet, and the project's view has no track
        self.assertEqual(self.cs.companion(self.store, BID, 1, "x"), (None, False))
        self.assertEqual((self.store.view(p)["tracks"], self.store.view(p)["clips"]), ([], {}))
        self.assertEqual(self.cs.clip_count(p), 0)

    def test_it_follows_the_book_and_is_saved_only_when_something_changed(self):
        _, p, clips = self.sync()
        ids, keys = [c.id for c in clips], len(self.artifacts.keys())
        _, again, _ = self.sync()
        self.assertEqual((again.updated, len(self.artifacts.keys())), (p.updated, keys), "nothing changed: nothing saved or stored")
        fill_line_3(self)  # line 3 is made
        _, _, clips = self.sync()
        self.assertEqual([c.id for c in clips], ids)
        self.assertEqual((clips[2].status, len(clips[2].takes)), ("ok", 1))
        st = self.state()  # lines 4 and 5 swapped: their clips go with them
        st["lines"][3], st["lines"][4] = st["lines"][4], st["lines"][3]
        self.put(st)
        _, _, clips = self.sync()
        self.assertEqual([c.id for c in clips], ids[:3] + [ids[4], ids[3]])
        self.assertEqual([c.payload["source"]["line"] for c in clips], [1, 2, 3, 4, 5])
        st = self.state()  # line 2 edited (a new request: a new key), and its generation failed
        st["lines"][1] = {**st["lines"][1], "text": "This is MY garden!", "key": "k-edited"}
        st["failures"]["k-edited"] = "the model stopped"
        self.put(st)
        old_take = clips[1].take
        _, p, clips = self.sync()
        self.assertEqual([c.id for c in clips], ids[:3] + [ids[4], ids[3]], "an edited line is the same line: its clip stays")
        self.assertEqual((clips[1].status, clips[1].extra["error"]), ("failed", {"key": "k-edited", "message": "the model stopped"}))
        self.assertEqual(clips[1].takes, [old_take], "its audio for the words before is kept, as a take")
        self.assertEqual(clips[1].payload["text"], "This is MY garden!")
        self.assertNotIn("k000000000000002", self.shelf().state(BID, 1)["results"], "the book is not given audio for words the line no longer has")
        st = self.state()  # the edit undone: its audio for those words is the line's again
        st["lines"][1] = {**st["lines"][1], "text": LINES[1]["text"], "key": "k000000000000002"}
        self.put(st)
        _, _, clips = self.sync()
        self.assertEqual((clips[1].status, clips[1].take), ("ok", old_take))
        self.assertEqual(self.state()["results"]["k000000000000002"]["path"], "studio/cache/line2.wav")
        st = self.state()  # lines removed
        st["lines"] = st["lines"][:2]
        self.put(st)
        _, p, clips = self.sync()
        self.assertEqual(len(clips), 2)
        self.assertEqual(len([c for c in p.clips.values() if c.track == self.cs.narration_track(p).id]), 2)

    def test_a_take_is_a_clone_the_book_can_write_over(self):
        _, _, clips = self.sync()
        line1 = os.path.join(self.ws, "studio/cache/line1.wav")
        with open(self.artifacts.path(clips[0].take), "rb") as f:
            kept = f.read()
        tone(line1, 1.0, 0.3, 330.0)  # written over in place (the same file)
        with open(self.artifacts.path(clips[0].take), "rb") as f:
            self.assertEqual(f.read(), kept, "the artifact is its own file")
        lines, _ = self.shelf().view(BID, 1)
        self.assertEqual(lines[0]["res"]["path"], os.path.relpath(self.artifacts.path(clips[0].take), self.ws),
                         "until the book is told, the line's audio is its take, not a file changed under it")
        made_again(self, 1)  # the book keeps it as made again
        _, _, again = self.sync()
        self.assertEqual(again[0].takes, [clips[0].take, again[0].take], "the line's new audio is its new take; the old one stays")
        with open(self.artifacts.path(again[0].take), "rb") as a, open(line1, "rb") as b:
            self.assertEqual(a.read(), b.read())
        self.assertEqual(self.shelf().view(BID, 1)[0][0]["res"]["path"], "studio/cache/line1.wav")

    def shelf(self):
        from kakapo import books

        return books.Shelf(self.ws)

    def test_a_cleared_cache_loses_no_audio(self):
        _, _, clips = self.sync()
        import shutil

        shutil.rmtree(self.cache)
        lines, _ = self.shelf().view(BID, 1)
        self.assertEqual([x["res"]["path"] if x.get("res") else None for x in lines],
                         [os.path.relpath(self.artifacts.path(c.take), self.ws) if c.takes else None for c in clips])
        lay, _, again = self.sync()
        self.assertEqual([x["audio"] for x in lay["lines"]], [True, True, False, True, True])
        self.assertEqual([c.take for c in again], [c.take for c in clips])

    def test_a_chapter_split_again_finds_its_lines_audio_by_their_request(self):
        _, _, clips = self.sync()
        lines = self.state()["lines"]
        shelf = self.shelf()
        shelf.reset(BID, 1)
        self.assertEqual(shelf.state(BID, 1)["lines"], [])
        _, p, gone = self.sync()
        self.assertEqual(gone, [])
        st = shelf.state(BID, 1)  # split again: the same lines, as new lines (no id), with the same requests
        st["lines"] = [{k: v for k, v in x.items() if k != "id"} for x in lines]
        shelf.put_state(BID, 1, st)
        _, _, again = self.sync()
        self.assertEqual([c.take for c in again], [c.take for c in clips], "each line's audio is found again, nothing made")
        self.assertEqual([c.status for c in again], ["ok", "ok", "pending", "ok", "ok"])
        ids = lambda cs: {c.payload["line"]["id"] for c in cs}  # noqa: E731
        self.assertTrue(ids(again).isdisjoint(ids(clips)), "they are new lines")

    def test_an_older_studio_writing_the_state_file_is_read_in(self):
        _, p, clips = self.sync()
        st = self.state()
        st["lines"].insert(0, {"label": "NARRATOR", "voice": "Ann", "text": "A new first line.", "key": "k-new"})  # no id: an older studio
        st["lines"][2]["mood"] = "sad"
        self.put(st)
        _, _, again = self.sync()
        self.assertEqual([c.id for c in again][1:], [c.id for c in clips], "its lines are found by their ids")
        self.assertEqual((again[0].status, again[0].payload["text"]), ("pending", "A new first line."))
        self.assertEqual(again[2].payload["direction"]["mood"], "sad")
        self.assertTrue(self.state()["lines"][0]["id"], "and given an id")
        self.assertEqual(self.state()["project"], p.id)

    def test_concurrent_keeping_loses_no_line(self):
        import threading

        shelf = self.shelf()
        shelf.state(BID, 1)
        errors = []

        def keep(i):
            try:
                with shelf.lock:
                    st = shelf.state(BID, 1)
                    st["lines"].append({"label": "NARRATOR", "voice": "Ann", "text": f"added {i}", "key": f"k-add-{i}"})
                    shelf.put_state(BID, 1, st)
            except Exception as ex:  # pragma: no cover - shown by the assertion
                errors.append(ex)

        threads = [threading.Thread(target=keep, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        _, _, clips = self.sync()
        self.assertEqual(sorted(c.payload["text"] for c in clips[5:]), sorted(f"added {i}" for i in range(8)))

    def test_it_cannot_be_changed_through_the_projects_api_and_stays_after_the_other_tracks(self):
        from kakapo.project.model import ProjectError

        _, p, clips = self.sync()
        tid = self.cs.narration_track(p).id
        says = "This track is the chapter's lines; change them in the book."
        for change in (lambda: self.store.change_clip(p.id, clips[0].id, gain_db=3.0), lambda: self.store.delete_clip(p.id, clips[0].id),
                       lambda: self.store.delete_track(p.id, tid), lambda: self.store.add_clip(p.id, tid, name="x"),
                       lambda: self.store.change_track(p.id, tid, mute=True), lambda: self.store.trim_clip(p.id, clips[0].id, 0.1)):
            with self.assertRaises(ProjectError) as e:
                change()
            self.assertEqual(str(e.exception), says)
        p, made = self.cs.companion(self.store, BID, 1, "x", create=True, music="音乐", sounds="音效")  # the page's first Add
        self.assertTrue(made)
        self.assertEqual([t.name for t in p.tracks], ["音乐", "音效", "Narration"])
        self.assertEqual([t["name"] for t in self.store.view(p)["tracks"]], ["音乐", "音效"])
        _, music = self.store.add_clip(p.id, p.tracks[0].id, name="bed", start_s=1.0)
        with self.assertRaises(ProjectError):
            self.store.move_clip(p.id, music.id, track=tid, start_s=0.0)
        self.store.add_track(p.id, "Speech", "dialogue")
        self.store.change_track(p.id, p.tracks[0].id, index=5)
        self.assertEqual([t.name for t in self.store.load(p.id).tracks], ["音效", "Speech", "音乐", "Narration"])
        self.assertEqual(self.cs.clip_count(self.store.load(p.id)), 0, "a clip without audio is not counted")
        _, _, after = self.sync()
        self.assertEqual([c.id for c in after], [c.id for c in clips], "the page's clips take no narration clip's id")


def wav_bytes(secs, freq, amp=0.3, sr=44100):
    t = np.arange(int(secs * sr)) / sr
    buf = io.BytesIO()
    sf.write(buf, (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32), sr, format="WAV", subtype="PCM_16")
    return buf.getvalue()


def band(x, sr, lo, hi):
    spec = np.abs(np.fft.rfft(x)) ** 2
    f = np.fft.rfftfreq(len(x), 1 / sr)
    return float(spec[(f >= lo) & (f < hi)].sum())


@unittest.skipUnless(HAVE_WEB and HAVE_FFMPEG, "needs fastapi, httpx and ffmpeg")
class RoutesTest(BuiltBook):
    def setUp(self):
        super().setUp()
        from fastapi.testclient import TestClient

        from kakapo.studio import server

        self.engine = speech_engine(self)
        self.client = TestClient(server.create_app(self.engine))
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        super().tearDown()

    def plain_export(self):
        r = self.client.post(f"/api/books/{BID}/chapters/1/export")
        self.assertEqual(r.status_code, 200, r.text)
        path = os.path.join(self.ws, "studio/books", BID, "export", r.json()["name"])
        with open(path, "rb") as f:
            return f.read(), path

    def test_the_layout_route_and_your_own_chapter(self):
        r = self.client.get(f"/api/books/{BID}/chapters/1/timeline")
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual(body["extras"], {"project": None, "clips": 0})
        self.assertEqual(len(body["lines"]), 5)
        self.assertAlmostEqual(body["lines"][1]["start_s"], 1.0 + int(SR * self.engine.pace["gap_change"]) / SR, places=5)
        self.assertEqual(self.client.get(f"/api/books/{BID}/chapters/9/timeline").status_code, 404)
        r = self.client.post("/api/own/timeline", json={"lines": own_lines(self.ws)})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertNotIn("extras", r.json())
        self.assertEqual(self.client.post("/api/own/timeline", json={"lines": "no"}).status_code, 400)

    def test_extras_are_made_once_and_hidden_from_the_projects_list(self):
        r = self.client.post(f"/api/books/{BID}/chapters/1/extras", json={"music": "Music", "sounds": "Sounds"})
        self.assertEqual(r.status_code, 200, r.text)
        p = r.json()
        self.assertTrue(p["made"])
        self.assertEqual([t["kind"] for t in p["tracks"]], ["music", "effects"])
        self.assertEqual(p["sample_rate"], SR)
        r = self.client.post(f"/api/books/{BID}/chapters/1/extras")
        self.assertEqual((r.json()["id"], r.json()["made"]), (p["id"], False))
        self.assertEqual(self.client.get("/api/projects").json(), [])
        self.assertEqual(self.client.get(f"/api/projects/{p['id']}").status_code, 200, "it is an ordinary project otherwise")
        self.assertEqual(self.client.get(f"/api/books/{BID}/chapters/1/timeline").json()["extras"], {"project": p["id"], "clips": 0})

    def test_your_own_chapter_is_a_chapter_the_studio_keeps(self):
        """Its lines and text are kept by the studio, as a chapter of a built-in book (books.OWN) no list shows: the
        same strip, Open in Timeline and export as a book's chapter; called by its first words, and its export kept
        under that name."""
        from kakapo import books

        own = f"/api/books/{books.OWN}/chapters/1"
        r = self.client.get(own)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((r.json()["lines"], r.json()["text"]), ([], ""), "made, empty, the first time it is asked for")
        text = 'He said "come in", and they came.\n\nThe end.'
        lines = [x for x in own_lines(self.ws) if x["res"]]  # every line with its audio
        r = self.client.put(f"{own}/lines", json={"lines": lines, "text": text})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["chapter"]["title"], 'He said "come in", and', "not named: its first words, whole words")
        got = self.client.get(own).json()
        self.assertEqual(got["text"], text, "as typed: its quotes are not a book's")
        self.assertEqual([x["text"] for x in got["lines"]], [x["text"] for x in lines])
        self.assertTrue(all(x["res"] for x in got["lines"]))
        self.assertNotIn(books.OWN, [b["id"] for b in self.client.get("/api/books").json()["books"]], "no book of the shelf's")
        self.assertNotIn(books.OWN, books.Shelf(self.ws).ids())
        for method, url, body in (("PATCH", f"/api/books/{books.OWN}", {"title": "x"}), ("DELETE", f"/api/books/{books.OWN}", None),
                                  ("POST", f"/api/books/{books.OWN}/merge?n=1", None),
                                  ("POST", "/api/books/run", {"book": books.OWN, "chapters": [1], "steps": ["generate"]})):
            r = self.client.request(method, url, json=body)
            self.assertEqual(r.status_code, 400, (method, url, r.text))
        self.assertEqual(len(self.client.get(f"{own}/timeline").json()["lines"]), len(lines))
        pid = self.client.post(f"{own}/open").json()["project"]
        got = self.client.get(f"/api/projects/{pid}?all=1").json()
        self.assertEqual(got["name"], 'He said "come in", and', "named as the chapter is called; its book has no title")
        [nar] = got["tracks"]
        self.assertEqual(nar["locked"], book_project.OWN_LOCKED, "its lines are changed in Your own chapter, not a book")
        self.client.patch(own, json={"title": "My chapter"})
        r = self.client.post(f"{own}/export", json={"title": "what an older page sent"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["name"].startswith("My chapter "), r.json())
        self.assertIsNone(r.json()["project"])
        listed = self.client.get("/api/exports").json()
        self.assertEqual([e["title"] for e in listed["other"]], ["My chapter"], "kept in Exports under its name, as before")
        self.assertNotIn(books.OWN, [b["book"]["id"] for b in listed["books"]])
        again = self.client.post(f"{own}/export", json={}).json()
        self.assertEqual(again["name"], r.json()["name"], "the same audio again takes the place of the one before")

    def test_chapters_of_your_own_are_added_named_and_deleted_one_by_one(self):
        """+ adds an empty one after the others; a name of its own replaces its first words ("" gives them back); a
        deleted one takes its lines and Music and Sounds with it, its number is never given again, exports are kept;
        the last one deleted, an empty one takes its place. A book's chapters are none of these."""
        from kakapo import books

        base = f"/api/books/{books.OWN}"
        self.assertEqual([c["n"] for c in self.client.get(base).json()["chapters"]], [1], "one, empty, the first time")
        listed = self.client.get("/api/books").json()["books"]
        self.assertTrue(listed and all(b["updated"] > 0 for b in listed), "when each book last changed: the sidebar's order")
        self.assertGreater(self.client.get(base).json()["updated"], 0)
        lines = [x for x in own_lines(self.ws) if x["res"]]
        self.client.put(f"{base}/chapters/1/lines", json={"lines": lines, "text": "The first one."})
        r = self.client.post(f"{base}/chapters")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((r.json()["added"], [(c["n"], c["title"], c["named"]) for c in r.json()["chapters"]]),
                         (2, [(1, "The first one", False), (2, "", False)]))
        self.assertEqual(self.client.get(f"{base}/chapters/2").json()["lines"], [], "a new one is empty")
        self.client.put(f"{base}/chapters/2/lines", json={"lines": lines[:1], "text": "The second one, longer than twenty-four."})
        got = self.client.patch(f"{base}/chapters/2", json={"title": "  Night   walk "}).json()
        self.assertEqual([(c["title"], c["named"]) for c in got["chapters"]], [("The first one", False), ("Night walk", True)])
        self.client.put(f"{base}/chapters/2/lines", json={"lines": lines[:1], "text": "Changed text."})
        self.assertEqual(self.client.get(base).json()["chapters"][1]["title"], "Night walk", "a name stays when the text changes")
        got = self.client.patch(f"{base}/chapters/2", json={"title": ""}).json()
        self.assertEqual((got["chapters"][1]["title"], got["chapters"][1]["named"]), ("Changed text", False))
        self.assertEqual(self.client.get(base).json()["chapters"][1]["progress"]["lines"], 1)
        self.client.post(f"{base}/chapters/2/extras", json={})
        pid = self.client.post(f"{base}/chapters/2/open").json()["project"]
        self.client.patch(f"{base}/chapters/2", json={"title": "Night walk"})
        out = self.client.post(f"{base}/chapters/2/export", json={}).json()
        r = self.client.delete(f"{base}/chapters/2")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual([c["n"] for c in r.json()["chapters"]], [1])
        self.assertEqual(self.client.get(f"/api/projects/{pid}").status_code, 404, "its project (Music, Sounds, lines) is gone")
        self.assertEqual(self.client.get(f"{base}/chapters/2").status_code, 404)
        self.assertIn(out["name"], [e["name"] for e in self.client.get("/api/exports").json()["other"]], "its export is kept")
        self.assertEqual(self.client.post(f"{base}/chapters").json()["added"], 3, "a deleted chapter's number is not given again")
        self.client.delete(f"{base}/chapters/1")
        got = self.client.delete(f"{base}/chapters/3").json()
        self.assertEqual([(c["n"], c["title"]) for c in got["chapters"]], [(4, "")], "the last one deleted: an empty one in its place")
        for method, url in (("POST", f"/api/books/{BID}/chapters"), ("PATCH", f"/api/books/{BID}/chapters/1"), ("DELETE", f"/api/books/{BID}/chapters/1")):
            r = self.client.request(method, url, json={"title": "x"} if method == "PATCH" else None)
            self.assertEqual(r.status_code, 400, (method, url, r.text))
        self.assertEqual(self.client.delete(f"{base}/chapters/9").status_code, 404)
        self.assertEqual(self.client.put(f"{base}/chapters/9/lines", json={"lines": [], "text": ""}).status_code, 404)

    def test_open_in_timeline_is_the_chapter_itself_with_its_lines_locked(self):
        r = self.client.post(f"/api/books/{BID}/chapters/1/open")
        self.assertEqual(r.status_code, 200, r.text)
        pid = r.json()["project"]
        self.assertEqual(self.client.post(f"/api/books/{BID}/chapters/1/open").json()["project"], pid, "the same project each time")
        self.assertEqual(self.client.get(f"/api/projects/{pid}").json()["tracks"], [], "as the strip is shown it: no lines")
        full = self.client.get(f"/api/projects/{pid}?all=1").json()
        [nar] = full["tracks"]
        self.assertEqual(nar["locked"], book_project.NARRATION_LOCKED)
        self.assertTrue(nar["hidden"])
        self.assertEqual(len(nar["clips"]), len(full["clips"]))
        self.assertGreater(len(nar["clips"]), 0)
        cid = nar["clips"][0]
        self.assertGreater(full["clips"][cid]["dur_s"], 0)
        r = self.client.patch(f"/api/projects/{pid}/clips/{cid}", json={"start_s": 3})
        self.assertGreaterEqual(r.status_code, 400)
        self.assertEqual(r.json()["detail"], book_project.NARRATION_LOCKED, "the page shows the sentence")
        self.assertEqual(self.client.post(f"/api/books/{BID}/chapters/9/open").status_code, 404)

    def test_export_without_extra_clips_is_the_narration_alone(self):
        r = self.client.post(f"/api/books/{BID}/chapters/1/export")
        self.assertEqual((r.status_code, r.json()["detail"]), (409, "1 lines have no audio yet (first: line 3)"))
        self.assertEqual(self.client.post(f"/api/books/{BID}/chapters/9/export").status_code, 404)
        self.assertEqual(self.client.post("/api/books/nope/chapters/1/export").status_code, 404)
        fill_line_3(self)
        r = self.client.post(f"/api/books/{BID}/chapters/1/export")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIsNone(r.json()["project"], "no tracks are in it")
        alone, path = self.plain_export()
        note = read_json(self, f"studio/books/{BID}/export/.1.json")
        self.assertEqual((sorted(note), len(note["lines"])), (["files", "lines", "mix_revision"], 5))
        self.assertTrue(note["mix_revision"].startswith("mix/1:"))
        kept = [x for x in feedback.read(feedback.file_of(self.ws)) if x["e"] == "kept"][-1]  # the record of takes has it
        self.assertEqual((kept["by"], kept["kind"], kept["book"], kept["chapter"], kept["takes"]), ("page", "chapter", BID, 1, note["files"]))
        self.assertEqual(os.listdir(os.path.dirname(path)).count(os.path.basename(path)), 1)
        self.assertEqual([f for f in os.listdir(os.path.dirname(path)) if f.endswith((".txt", ".wav"))], [], "nothing is left beside it")
        # with an (empty) companion, the chapter export is the same file, to the byte
        self.client.post(f"/api/books/{BID}/chapters/1/extras")
        again, _ = self.plain_export()
        self.assertEqual(alone, again)
        self.assertEqual(read_json(self, f"studio/books/{BID}/export/.1.json"), note)
        self.assertEqual(self.client.post(f"/api/books/{BID}/chapters/1/timeline/export").status_code, 404, "there is one export route")

    def test_export_status_follows_audible_edits_and_undo_without_opening_audio(self):
        from unittest.mock import patch

        from kakapo import books
        from kakapo.project.store import LOCKED

        fill_line_3(self)
        base = f"/api/books/{BID}/chapters/1"
        shelf = books.Shelf(self.ws, self.store)

        def current():
            with (patch.object(sf, "info", side_effect=AssertionError("status probed the audio")),
                  patch.object(self.store, "load", wraps=self.store.load) as load):
                name = shelf.progress(BID, 1)["exported"]
                self.assertEqual(load.call_count, 1)
                return name

        dry, _ = self.plain_export()
        p = self.client.post(base + "/extras").json()
        pid = p["id"]
        music, sounds = [t["id"] for t in p["tracks"]]
        self.assertTrue(current())
        takes = [self.store.artifacts.put_bytes(wav_bytes(1, hz), "wav") for hz in (3000., 3500.)]
        _, clip = self.store.add_clip(pid, music, takes=takes, start_s=.25)
        self.assertIsNone(current())
        self.plain_export()
        self.assertTrue(current())
        self.store.change_track(pid, sounds, mute=True)
        self.store.add_clip(pid, sounds, takes=takes, start_s=.5)
        self.store.change_clip(pid, clip.id, name="Renamed", checks={"heard": True})
        saved = self.store.load(pid)
        saved.track(sounds).extra[LOCKED] = True
        saved.extra["voice_pan"] = {"gone": -.8, book_project.narration_clips(saved)[0].id: True}
        self.store.save(saved)
        self.assertTrue(current())
        for change in (dict(gain_db=-3), dict(pan=.6), dict(chosen=1), dict(start_s=.5), dict(trim={"end_s": .4})):
            self.store.change_clip(pid, clip.id, **change)
            self.assertIsNone(current(), change)
            self.store.save(saved)
            self.assertTrue(current())
        for change in (dict(gain_db=-2), dict(mute=True)):
            self.store.change_track(pid, music, **change)
            self.assertIsNone(current(), change)
            self.store.save(saved)
            self.assertTrue(current())
        positioned = self.store.load(pid)
        positioned.extra["voice_pan"] = {book_project.narration_clips(positioned)[1].id: -.4}
        self.store.save(positioned)
        self.assertIsNone(current())
        copy = self.client.post(base + "/export", json={"mix": "narration"}).json()
        self.assertEqual(self.client.get(copy["url"]).content, dry)
        self.assertIsNone(current(), "a separate narration copy must leave the mix status unchanged")
        self.store.save(saved)
        self.assertTrue(current())
        book_project.narration_track(positioned).solo = True
        self.store.save(positioned)
        self.assertEqual(self.plain_export()[0], dry)
        self.store.change_clip(pid, clip.id, gain_db=-5)
        self.assertTrue(current(), "a backing edit cannot change a saved narration solo")
        self.store.save(saved)
        self.assertIsNone(current())
        self.plain_export()
        self.assertTrue(current())
        self.assertNotIn("mix_revision", shelf.state(BID, 1))
        self.assertNotIn("mix_revision", read_json(self, f"studio/books/{BID}/state/1.json"))
        note = f"studio/books/{BID}/export/.1.json"
        old = read_json(self, note)
        del old["mix_revision"]
        self.write_json(note, old)
        self.store.change_track(pid, music, mute=True)
        self.assertTrue(current(), "legacy notes still compare the narration files")

    def test_export_is_refused_with_the_findings_when_a_track_may_not_be_used(self):
        from kakapo.project.artifacts import ArtifactStore
        from kakapo.project.store import ProjectStore

        fill_line_3(self)
        p = self.client.post(f"/api/books/{BID}/chapters/1/extras").json()
        store = ProjectStore(self.ws, ArtifactStore(self.ws))
        path = os.path.join(self.ws, "bed.wav")
        with open(path, "wb") as f:
            f.write(wav_bytes(1.0, 3000.0, 0.2))
        licence = {"name": "Some Music Model", "commercial_use": "no", "outputs": "non-commercial", "hosted_service": "no", "verified": False}
        take = store.artifacts.put(path, origin="made", op="music/1", plugin="some.music-model", licence=licence, inputs=[], name="bed.wav")
        store.add_clip(p["id"], p["tracks"][0]["id"], [take], name="bed", start_s=0.5)
        self.assertEqual(self.client.patch(f"/api/projects/{p['id']}", json={"policy": "commercial-safe"}).status_code, 200)
        r = self.client.post(f"/api/books/{BID}/chapters/1/export")
        self.assertEqual(r.status_code, 409, r.text)
        body = r.json()
        self.assertIn("may not be used that way", body["detail"])
        by = {f["clip_name"]: f for f in body["findings"]}
        self.assertEqual(by["bed"]["plugin"], "some.music-model")
        self.assertEqual(sorted(by), sorted(["bed", *(f"{i}. {x['text']}" for i, x in enumerate(LINES, 1))]),
                         "the lines are checked too: the fixture's say nothing of what made them")
        self.assertEqual(body["report"]["findings"], body["findings"])
        self.assertFalse(os.path.isdir(os.path.join(self.ws, "studio/books", BID, "export"))
                         and os.listdir(os.path.join(self.ws, "studio/books", BID, "export")), "nothing is written")
        self.assertEqual(self.client.patch(f"/api/projects/{p['id']}", json={"policy": "personal"}).status_code, 200)
        self.assertEqual(self.client.post(f"/api/books/{BID}/chapters/1/export").json()["project"], p["id"])

    def test_the_lines_alone_are_checked_too(self):
        from kakapo.studio import chapter_strip

        fill_line_3(self)
        self.client.get(f"/api/books/{BID}/chapters/1/timeline")
        p = chapter_strip.find_companion(self.store, BID, 1)
        self.store.change(p.id, policy="commercial-safe")
        r = self.client.post(f"/api/books/{BID}/chapters/1/export")
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(len(r.json()["findings"]), 5, "no track under them: the lines themselves")
        dry = self.client.post(f"/api/books/{BID}/chapters/1/export", json={"mix": "narration"})
        self.assertEqual(dry.status_code, 409)
        self.assertEqual(len(dry.json()["findings"]), 5)
        self.store.change(p.id, policy="personal")
        self.assertEqual(self.client.post(f"/api/books/{BID}/chapters/1/export").status_code, 200)

    def test_saved_pan_only_changes_the_current_mix_and_preserves_the_dry_narration(self):
        from kakapo.studio import chapter_strip
        from kakapo.tts import joining

        fill_line_3(self)
        base = f"/api/books/{BID}/chapters/1"
        plain, path = self.plain_export()
        original_lufs = joining.lufs(path)
        original_layout = self.client.get(base + "/timeline").json()["lines"]
        original_index = read_json(self, f"studio/books/{BID}/export/.1.json")
        project = chapter_strip.find_companion(self.store, BID, 1)
        clips = book_project.narration_clips(project)
        speech = [clip.to_dict() for clip in clips]
        self.assertEqual(sf.info(path).channels, 1)
        project.extra["voice_pan"] = {clips[1].id: -.8, clips[4].id: .8, "gone": -1, clips[2].id: True, clips[3].id: 1.1}
        self.store.save(project)
        layout = self.client.get(base + "/timeline").json()["lines"]
        self.assertEqual([r.get("pan") for r in layout], [None, -.8, None, None, .8])
        self.assertEqual([{k: v for k, v in row.items() if k != "pan"} for row in layout], original_layout)
        _, path = self.plain_export()
        stereo, sr = sf.read(path, dtype="float32", always_2d=True)
        self.assertEqual(stereo.shape[1], 2)
        self.assertAlmostEqual(joining.lufs(path), original_lufs, delta=.4)
        for row in layout:
            start = round((row["start_s"] + .1) * sr)
            end = round((row["start_s"] + row["dur_s"] - .1) * sr)
            power = np.mean(stereo[start:end] ** 2, axis=0)
            self.assertAlmostEqual(float((power[1] - power[0]) / power.sum()), row.get("pan", 0), delta=.04)
        index = read_json(self, f"studio/books/{BID}/export/.1.json")
        self.assertEqual(index["lines"], original_index["lines"])
        self.assertEqual(index["mix"], project.id)
        dry = self.client.post(base + "/export", json={"mix": "narration"}).json()
        self.assertEqual(self.client.get(dry["url"]).content, plain)
        after = self.store.load(project.id)
        self.assertEqual([clip.to_dict() for clip in book_project.narration_clips(after)], speech)
        self.assertEqual(after.extra["voice_pan"], project.extra["voice_pan"])
        book_project.narration_track(after).solo = True
        self.store.save(after)
        self.assertFalse(any("pan" in r for r in self.client.get(base + "/timeline").json()["lines"]))
        self.assertEqual(self.plain_export()[0], plain)

    def test_spatial_mix_preserves_a_manual_stereo_bed_and_backing_tail(self):
        from kakapo.studio import chapter_strip

        fill_line_3(self)
        base = f"/api/books/{BID}/chapters/1"
        p = self.client.post(base + "/extras").json()
        project = chapter_strip.find_companion(self.store, BID, 1)
        project.extra["voice_pan"] = {book_project.narration_clips(project)[1].id: -.6}
        self.store.save(project)
        end = self.client.get(base + "/timeline").json()["duration_s"]
        key = self.store.artifacts.put_bytes(wav_bytes(1, 3000., .15), "wav")
        _, clip = self.store.add_clip(project.id, p["tracks"][0]["id"], takes=[key], name="Manual", start_s=end - .25)
        self.store.change_clip(project.id, clip.id, pan=1)
        _, path = self.plain_export()
        stereo, sr = sf.read(path, dtype="float32", always_2d=True)
        tail = stereo[round((end + .1) * sr):round((end + .5) * sr)]
        self.assertEqual(len(tail), round(.4 * sr))
        self.assertGreater(float(np.max(abs(tail[:, 1]))), .04)
        self.assertLess(float(np.max(abs(tail[:, 0]))), .002)
        self.assertEqual(self.store.load(project.id).clip(clip.id).pan, 1)

    def test_backing_pan_alone_matches_preview_and_preserves_mono_loudness(self):
        from kakapo.project.store import LOCKED
        from kakapo.studio.conversation import preview
        from kakapo.tts import joining

        fill_line_3(self)
        base = f"/api/books/{BID}/chapters/1"
        dry, _ = self.plain_export()
        p = self.client.post(base + "/extras").json()
        key = self.store.artifacts.put_bytes(wav_bytes(1, 3000., .12), "wav")
        _, clip = self.store.add_clip(p["id"], p["tracks"][0]["id"], takes=[key], name="Knock", start_s=.25)
        _, path = self.plain_export()
        self.assertEqual(sf.info(path).channels, 1)
        mono_lufs = joining.lufs(path)
        for pan in (-1, 1):
            project, _ = self.store.change_clip(p["id"], clip.id, pan=pan)
            if pan == 1:
                project.track(clip.track).extra[LOCKED] = True
                self.store.save(project)
            audition = preview.sample(project, self.store.artifacts)
            _, path = self.plain_export()
            self.assertAlmostEqual(joining.lufs(path), mono_lufs, delta=.4)
            for source in (io.BytesIO(audition), path):
                x, sr = sf.read(source, dtype="float32", always_2d=True)
                self.assertEqual(x.shape[1], 2)
                left, right = [band(side, sr, 2900, 3100) for side in x.T]
                self.assertAlmostEqual((right - left) / (right + left), pan, delta=.02)
            self.assertEqual(self.store.load(p["id"]).track(clip.track), project.track(clip.track))
        copy = self.client.post(base + "/export", json={"mix": "narration"}).json()
        self.assertEqual(self.client.get(copy["url"]).content, dry)

    def test_stereo_bed_without_pan_respects_mutes_solo_and_duration(self):
        fill_line_3(self)
        base = f"/api/books/{BID}/chapters/1"
        dry, _ = self.plain_export()
        end = self.client.get(base + "/timeline").json()["duration_s"]
        p = self.client.post(base + "/extras").json()
        music, sounds = [t["id"] for t in p["tracks"]]
        mono = self.store.artifacts.put_bytes(wav_bytes(1, 2000., .1), "wav")
        self.store.add_clip(p["id"], music, takes=[mono])
        centred, _ = self.plain_export()
        buf = io.BytesIO()
        time = np.arange(44100) / 44100
        sf.write(buf, .12 * np.sin(2 * np.pi * time[:, None] * [3000, 4500]), 44100, format="WAV")
        stereo = self.store.artifacts.put_bytes(buf.getvalue(), "wav")
        self.store.add_clip(p["id"], sounds, takes=[stereo], start_s=end - .25)
        _, path = self.plain_export()
        audio, sr = sf.read(path, dtype="float32", always_2d=True)
        self.assertEqual(audio.shape[1], 2)
        left, right = audio[round((end + .1) * sr):round((end + .5) * sr)].T
        self.assertEqual(len(left), round(.4 * sr))
        for a, b, hz in [(left, right, 3000), (right, left, 4500)]:
            self.assertGreater(band(a, sr, hz - 50, hz + 50), 100 * band(b, sr, hz - 50, hz + 50) + 1e-6)
        self.store.change_track(p["id"], music, solo=True)
        self.assertEqual(self.plain_export()[0], centred)
        self.store.change_track(p["id"], music, solo=False)
        self.store.change_track(p["id"], sounds, mute=True)
        self.assertEqual(self.plain_export()[0], centred)
        self.store.change_track(p["id"], music, mute=True)
        self.assertEqual(self.plain_export()[0], dry)

    def test_explicit_narration_copy_preserves_mixed_export_and_manual_layers(self):
        fill_line_3(self)
        base = f"/api/books/{BID}/chapters/1"
        original, _ = self.plain_export()
        p = self.client.post(base + "/extras").json()
        track = p["tracks"][0]["id"]
        added = self.client.post(f"/api/projects/{p['id']}/import", data={"track": track, "start_s": "0.5"},
                                 files={"file": ("bed.wav", wav_bytes(2, 2600, .15), "audio/wav")})
        self.assertEqual(added.status_code, 200, added.text)
        self.store.change_track(p["id"], track, gain_db=-5)
        current = self.client.post(base + "/export", json={"mix": "current"}).json()
        mixed = self.client.get(current["url"]).content
        self.assertNotEqual(original, mixed)
        manual = self.store.load(p["id"]).to_dict()
        index = read_json(self, f"studio/books/{BID}/export/.1.json")
        copy = self.client.post(base + "/export", json={"mix": "narration"})
        self.assertEqual(copy.status_code, 200, copy.text)
        result = copy.json()
        self.assertIsNone(result["project"])
        self.assertEqual(result["mix"], "narration")
        self.assertTrue(result["url"].startswith("/audio?path=studio/exports/"))
        self.assertEqual(self.client.get(result["url"]).content, original)
        self.assertEqual(self.client.get(current["url"]).content, mixed)
        self.assertEqual(self.store.load(p["id"]).to_dict(), manual)
        self.assertEqual(read_json(self, f"studio/books/{BID}/export/.1.json"), index)
        self.assertEqual(self.client.post(base + "/export", json={"mix": "unsupported"}).status_code, 422)

    def test_export_with_music_has_it_in_the_mix_and_the_narration_in_its_place(self):
        fill_line_3(self)
        plain, plain_path = self.plain_export()
        p = self.client.post(f"/api/books/{BID}/chapters/1/extras").json()
        music = p["tracks"][0]["id"]
        r = self.client.post(f"/api/projects/{p['id']}/import", data={"track": music, "start_s": "0.5"},
                             files={"file": ("bed.wav", wav_bytes(3.0, 3000.0, 0.2), "audio/wav")})
        self.assertEqual(r.status_code, 200, r.text)
        layout = self.client.get(f"/api/books/{BID}/chapters/1/timeline").json()
        self.assertEqual(layout["extras"]["clips"], 1)
        r = self.client.post(f"/api/books/{BID}/chapters/1/export")
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual(body["project"], p["id"])
        self.assertTrue(body["url"].startswith("/audio?path=studio/books/"))
        kept = [x for x in feedback.read(feedback.file_of(self.ws)) if x["e"] == "kept"][-1]  # the record of takes has this export
        self.assertEqual((kept["by"], kept["kind"], kept["book"], kept["chapter"]), ("page", "chapter", BID, 1))
        self.assertEqual(kept["takes"], read_json(self, f"studio/books/{BID}/export/.1.json")["files"])
        mixed_path = os.path.join(self.ws, "studio/books", BID, "export", body["name"])
        self.assertEqual(os.path.dirname(mixed_path), os.path.dirname(plain_path))
        self.assertFalse(os.path.exists(plain_path) and plain_path != mixed_path, "the chapter has one MP3")
        tmp = os.path.join(self.ws, "plain.mp3")
        with open(tmp, "wb") as f:
            f.write(plain)
        a = decode(tmp)
        b = decode(mixed_path)
        self.assertLess(abs(len(a) - len(b)), 0.05 * 44100, "as long as the narration (the music ends before it)")
        n = min(len(a), len(b))
        a, b = a[:n], b[:n]
        # the music: energy around 3 kHz, which the narration (220-1100 Hz tones) does not have
        self.assertGreater(band(b, 44100, 2900, 3100), 100 * band(a, 44100, 2900, 3100) + 1e-6)
        # the narration where it was: the voice band lines up best with no shift, and differs little
        lo = lambda x: np.fft.irfft(np.fft.rfft(x) * (np.fft.rfftfreq(len(x), 1 / 44100) < 1500), len(x))  # noqa: E731
        la, lb = lo(a), lo(b)
        lags = range(-200, 201, 10)
        best = max(lags, key=lambda k: float(np.dot(la[max(0, k):n + min(0, k)], lb[max(0, -k):n - max(0, k)])))
        self.assertEqual(best, 0)
        self.assertLess(float(np.sum((la - lb) ** 2)), 0.05 * float(np.sum(la ** 2)))
        note = read_json(self, f"studio/books/{BID}/export/.1.json")
        self.assertEqual(note["mix"], p["id"])
        self.assertEqual(len(note["lines"]), 5)


    def test_the_music_follows_its_line_and_every_export_of_the_chapter_has_it(self):
        p = self.client.post(f"/api/books/{BID}/chapters/1/extras").json()
        before = self.client.get(f"/api/books/{BID}/chapters/1/timeline").json()["lines"]
        r = self.client.post(f"/api/projects/{p['id']}/import", data={"track": p["tracks"][0]["id"], "start_s": str(before[3]["start_s"] + 0.1)},
                             files={"file": ("bed.wav", wav_bytes(0.5, 3000.0, 0.2), "audio/wav")})
        self.assertEqual(r.status_code, 200, r.text)
        clip, = self.client.get(f"/api/projects/{p['id']}").json()["clips"].values()
        seen = {"starts": {clip["id"]: clip["start_s"]}}  # where the page has it
        self.assertAlmostEqual(clip["start_s"], before[3]["start_s"] + 0.1, places=4)
        r = self.client.post(f"/api/books/{BID}/chapters/1/extras/follow", json=seen)
        self.assertEqual((r.status_code, r.json()), (200, {"moved": 0, "project": p["id"]}))
        fill_line_3(self)  # line 3 is made: as long as it is, not as it was estimated, so line 4 starts somewhere else
        after = self.client.get(f"/api/books/{BID}/chapters/1/timeline").json()["lines"]
        self.assertGreater(abs(after[3]["start_s"] - before[3]["start_s"]), 0.05)
        self.assertEqual(self.client.post(f"/api/books/{BID}/chapters/1/extras/follow", json=seen).json()["moved"], 1)
        self.assertEqual(self.client.post(f"/api/books/{BID}/chapters/1/extras/follow").json()["moved"], 0, "nothing said: nothing to compare")
        clip, = self.client.get(f"/api/projects/{p['id']}").json()["clips"].values()
        self.assertAlmostEqual(clip["start_s"], after[3]["start_s"] + 0.1, places=4)
        self.assertEqual(self.client.post(f"/api/books/{BID}/chapters/2/extras/follow").json(), {"moved": 0, "project": None})
        self.assertEqual(self.client.post("/api/books/nope/chapters/1/extras/follow").status_code, 404)
        # the chapter's own export (the book job's Export step and Export Again make it the same way): the music is in it
        _, path = self.plain_export()
        x = decode(path)
        at = int((after[3]["start_s"] + 0.1) * 44100)
        self.assertGreater(band(x[at:at + 22050], 44100, 2900, 3100), 100 * band(x[:at - 2205], 44100, 2900, 3100) + 1e-6,
                           "where line 4 is now, and not before it")
        self.assertEqual(read_json(self, f"studio/books/{BID}/export/.1.json")["mix"], p["id"])


def test_spatial_peak_limiter_sees_across_the_streaming_boundary(tmp_path):
    from kakapo.project import mixdown
    from kakapo.studio.chapter_strip import EXPORT_SR, _spatial_mix

    boundary = 1 << 17
    x = np.full(boundary + 1200, .2, np.float32)
    x[boundary - 4:boundary + 4] = 2.
    joined, out = tmp_path / "voice.wav", tmp_path / "mix.wav"
    sf.write(joined, x, EXPORT_SR, subtype="FLOAT")
    _spatial_mix(joined, out, [], np.empty((0, 2), np.float32))
    expected = mixdown.limit(np.repeat((x * np.float32(2 ** -.5))[:, None], 2, axis=1), EXPORT_SR)
    np.testing.assert_allclose(sf.read(out, dtype="float32")[0], expected, atol=1e-6, rtol=0)


def decode(path):
    import subprocess

    raw = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", path, "-ac", "1", "-ar", "44100", "-f", "f32le", "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.float32).astype(np.float64)


if __name__ == "__main__":
    unittest.main()
