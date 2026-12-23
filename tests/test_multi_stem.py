"""Generic multi-stem separation (separate/1 with declared stems): a plugin declares any safe, ordered stem ids; a plan
step asks for some of them; the host checks the result before keeping anything and places one aligned, editable track
per stem in one save, optionally muting the original so nothing plays twice. Run through the real executor and real
worker processes of a stand-in model (tests/plugins_stems/worker.py), with 2, 4 and 6 stems and the ways a result can be
wrong. The legacy speech/music plugins (tests/plugins/test.split) keep working as before."""
import json
import os
import shutil
from pathlib import Path

import soundfile as sf

from kakapo.runtime import discovery, select
from kakapo.runtime.executor import PlanError
from tests.test_executor import ExecutorCase, write_wav
from tests.test_pool import make_registry

HERE = Path(__file__).resolve().parent / "plugins_stems"
TWO = ["vocals", "other"]
FOUR = ["vocals", "drums", "bass", "other"]
SIX = ["vocals", "drums", "bass", "guitar", "piano", "other"]


def install_stems(ws, pid, stems, mode="ok"):
    """A stand-in separator declaring `stems`, installed as plugin `pid`; mode: what its worker gets wrong (worker.py)."""
    dest = Path(ws) / "work" / "plugins" / pid
    dest.mkdir(parents=True, exist_ok=True)
    for f in ("worker.py", "lock.txt"):
        shutil.copy(HERE / f, dest / f)
    (dest / "plugin.toml").write_text(f'''[plugin]
id = "{pid}"
name = "Stems {len(stems)} {mode}"
version = "1.0.0"
protocol = 1
code_licence = "Apache-2.0"

[about]
en = "Splits a recording into stems, for the tests only."
zh = "把录音分成多条音轨，仅供测试。"

[licence]
weights = "Apache-2.0"
commercial_use = "yes"
outputs = "unrestricted"
verified = false

[[variant]]
name = "cpu"
backend = "cpu"
python = "3.13"
lock = "lock.txt"
entry = "worker.py"
args = ["--mode", "{mode}"]
memory_gb = 0.1
[[variant.weights]]
name = "main"
source = "script"
size_mb = 0

[[op]]
contract = "separate/1"
stems = {json.dumps(stems)}
batch = 1
''')
    return dest


class StemsCase(ExecutorCase):
    def setUp(self):
        super().setUp()
        for pid, stems, mode in (("test.stems2", TWO, "ok"), ("test.stems4", FOUR, "ok"), ("test.stems6", SIX, "ok"),
                                 ("test.short", FOUR, "short"), ("test.missing", FOUR, "missing"),
                                 ("test.extra", FOUR, "extra"), ("test.elsewhere", FOUR, "elsewhere")):
            install_stems(self.ws, pid, stems, mode)
        self.reg = make_registry(self.ws)
        self.ex = self.executor(self.pool)

    def split(self, plugin, stems, original="mute", **more):
        args = {"stems": stems, **({"original": original} if original else {})}
        return self.run_plan([{"op": "separate/1", "clip": self.clip, "plugin": plugin, "args": args, **more}])

    def stem_clips(self, p):
        """{stem: clip}, in the order of their tracks."""
        return {p.clips[cid].payload["stem"]: p.clips[cid] for t in p.tracks for cid in t.clips if p.clips[cid].payload.get("stem")}


class MultiStemTest(StemsCase):
    def check_tracks(self, plugin, stems):
        before = self.project()
        src = before.clip(self.clip)
        st = self.split(plugin, stems)
        self.assertEqual(st["state"], "done", st)
        p = self.project()
        made = self.stem_clips(p)
        self.assertEqual(list(made), stems)  # one clip per stem, in the order asked
        times = self.store.times(p)
        names = []
        for stem, c in made.items():
            t = p.track(c.track)
            names.append(t.name)
            self.assertNotEqual(t.id, src.track)
            self.assertFalse(t.mute)
            self.assertEqual(t.clips, [c.id])  # its own track
            self.assertEqual(times[c.id][0], times[self.clip][0])  # aligned with the source
            self.assertEqual(c.trim["start_s"], src.trim["start_s"])
            self.assertEqual(c.trim["end_s"], src.trim["end_s"])
            info, srcinfo = sf.info(str(self.artifacts.path(c.take))), sf.info(str(self.artifacts.path(src.take)))
            self.assertEqual((info.frames, info.samplerate), (srcinfo.frames, srcinfo.samplerate))  # exactly as long
        self.assertEqual(names, [f"{s.capitalize()} · {src.name}" for s in stems])
        # the original is kept as it was, alone on its track, which is muted so nothing plays twice
        orig = p.clip(self.clip)
        self.assertEqual((orig.takes, orig.trim, orig.track, times[self.clip]), (src.takes, src.trim, src.track, self.store.times(before)[self.clip]))
        self.assertTrue(p.track(orig.track).mute)
        return p

    def test_two_four_and_six_stems_each_get_an_aligned_track(self):
        for plugin, stems in (("test.stems2", TWO), ("test.stems4", FOUR), ("test.stems6", SIX)):
            with self.subTest(plugin=plugin):
                p = self.check_tracks(plugin, stems)
                rep = discovery.inspect(self.reg.get(plugin), self.ws)
                task = discovery.task(rep, "separate/1")
                self.assertEqual((task["state"], task["by"]), ("verified", "run"))
                self.assertEqual(task["capabilities"]["stems"]["verified"], stems)
                self.assertEqual(task["capabilities"]["stems"]["state"], "verified")
                for c in list(self.stem_clips(p).values()):  # the next model starts from the recording alone
                    self.store.delete_clip(self.p.id, c.id)
                for t in list(self.project().tracks):
                    if not t.clips:
                        self.store.delete_track(self.p.id, t.id)
                self.store.change_track(self.p.id, self.project().clip(self.clip).track, mute=False)

    def test_a_subset_is_made_and_only_it_is_verified(self):
        st = self.split("test.stems6", ["drums", "piano"])
        self.assertEqual(st["state"], "done", st)
        self.assertEqual(sorted(self.stem_clips(self.project())), ["drums", "piano"])
        rep = discovery.inspect(self.reg.get("test.stems6"), self.ws)
        stems = discovery.capabilities(rep, "separate/1")["stems"]
        self.assertEqual(stems["value"], SIX)  # what it declares (and reported at load) stays whole
        self.assertEqual(stems["verified"], ["drums", "piano"])
        self.assertEqual(stems["state"], "expected")  # not every stem was made here
        self.assertEqual(stems["source"], "runtime")  # the model's own report at load outranks the manifest
        self.assertEqual(discovery.supports(rep, "separate/1", ["stem:piano"])["state"], "verified")
        self.assertEqual(discovery.supports(rep, "separate/1", ["stem:guitar"])["state"], "expected")
        self.assertEqual(discovery.supports(rep, "separate/1", ["stem:kazoo"])["state"], "unsupported")

    def test_run_again_makes_new_takes_not_new_tracks(self):
        self.assertEqual(self.split("test.stems4", FOUR)["state"], "done")
        first = self.project()
        ids = {k: c.id for k, c in self.stem_clips(first).items()}
        self.assertEqual(self.split("test.stems6", FOUR)["state"], "done")
        again = self.project()
        self.assertEqual({k: c.id for k, c in self.stem_clips(again).items()}, ids)
        self.assertEqual(len(again.tracks), len(first.tracks))
        self.assertEqual(len(again.clips), len(first.clips))

    def test_a_shared_track_keeps_playing_and_the_original_moves_to_a_muted_track(self):
        p = self.project()
        src = p.clip(self.clip)
        other = self.artifacts.put(write_wav(os.path.join(self.ws, "other.wav")), name="other.wav")
        _, neighbour = self.store.add_clip(self.p.id, src.track, [other], name="other", start_s=5.0)
        start = self.store.times(p)[self.clip][0]
        self.assertEqual(self.split("test.stems2", TWO)["state"], "done")
        p = self.project()
        moved = p.clip(self.clip)
        self.assertNotEqual(moved.track, src.track)
        self.assertEqual(p.track(moved.track).name, "interview (original)")
        self.assertTrue(p.track(moved.track).mute)
        self.assertFalse(p.track(src.track).mute)
        self.assertEqual(p.track(src.track).clips, [neighbour.id])
        self.assertEqual(self.store.times(p)[self.clip][0], start)
        self.assertEqual((moved.takes, moved.trim), (src.takes, src.trim))

    def test_shared_flow_track_keeps_later_clips_in_sync(self):
        _, flow = self.store.add_track(self.p.id, "Narration", layout="flow")
        self.store.move_clip(self.p.id, self.clip, track=flow.id, start_s=1.0)
        _, later = self.store.add_clip(self.p.id, flow.id, [self.source_key], name="next", start_s=2.0)
        before = self.store.times(self.project())
        self.assertEqual(self.split("test.stems4", FOUR)["state"], "done")
        after = self.store.times(self.project())
        self.assertAlmostEqual(after[later.id][0], before[later.id][0], delta=1 / 44100)

    def test_an_unrelated_track_named_vocals_is_left_alone(self):
        _, own = self.store.add_track(self.p.id, "Vocals")
        self.assertEqual(self.split("test.stems4", FOUR)["state"], "done")
        p = self.project()
        self.assertEqual(p.track(own.id).clips, [])
        self.assertNotEqual(self.stem_clips(p)["vocals"].track, own.id)

    def test_model_report_guides_both_named_and_automatic_choices(self):
        registered = self.reg.get("test.stems4")
        discovery.record_settings(registered, self.ws, "separate/1", {"stems": ["violin"]})
        step = {"op": "separate/1", "clip": self.clip, "args": {"stems": ["violin"]}}
        for name in (None, registered.id):
            plugin, _, missing = self.ex.choice(dict(step, plugin=name), self.project())
            self.assertIsNone(missing)
            self.assertEqual(plugin.id, registered.id)
        self.assertEqual(list(registered.op("separate/1").stems), FOUR)

    def test_keep_leaves_the_original_playing_as_before(self):
        self.assertEqual(self.split("test.stems4", FOUR, original=None)["state"], "done")
        p = self.project()
        self.assertFalse(any(t.mute for t in p.tracks))

    def test_a_model_is_chosen_for_the_stems_asked(self):
        """Unpinned, a step asking for drums goes to a model that declares drums, never to the speech/music plugins."""
        plugin, _, missing = self.ex.choice({"op": "separate/1", "clip": self.clip, "args": {"stems": ["drums"]}}, self.project())
        self.assertIsNone(missing)
        self.assertIn("drums", plugin.op("separate/1").stems)
        plugin, _, missing = self.ex.choice({"op": "separate/1", "clip": self.clip, "args": {"stems": ["speech", "music"]}}, self.project())
        self.assertFalse(plugin.op("separate/1").stems)  # the legacy plugins: speech, music and other by default
        _, _, missing = self.ex.choice({"op": "separate/1", "clip": self.clip, "args": {"stems": ["kazoo"]}}, self.project())
        self.assertIsNotNone(missing)

    def test_a_named_model_must_make_every_stem(self):
        before = self.raw()
        st = self.split("test.stems4", ["vocals", "piano"])
        self.assertEqual(st["state"], "failed")
        self.assertIn("piano", st["steps"][0]["error"])
        self.assertEqual(self.raw()["clips"], before["clips"])
        st = self.split("test.split", ["drums"])
        self.assertEqual(st["state"], "failed")

    def test_unsafe_or_too_many_stems_are_refused_before_anything_runs(self):
        for stems in (["Drums"], ["../x"], ["a b"], [f"s{i}" for i in range(17)], "vocals", [1], [], ["vocals\n"], ["vocals", "drums\n"]):
            with self.subTest(stems=stems), self.assertRaises(PlanError):
                self.ex.start(self.p.id, [{"op": "separate/1", "clip": self.clip, "args": {"stems": stems}}])
        with self.assertRaises(PlanError):
            self.ex.start(self.p.id, [{"op": "separate/1", "clip": self.clip, "args": {"stems": ["vocals"], "original": "delete"}}])


class BadResultTest(StemsCase):
    """A result that is not what was asked for: the step fails with one sentence, nothing is stored under its request
    key (so it is never reused), and the project is exactly as it was."""

    def check_refused(self, plugin, words):
        before = self.raw()
        st = self.split(plugin, FOUR)
        self.assertEqual(st["state"], "failed", st)
        self.assertIn(words, st["steps"][0]["error"])
        self.assertEqual(st["steps"][0]["artifacts"], [])
        after = self.raw()
        self.assertEqual((after["clips"], after["tracks"]), (before["clips"], before["tracks"]))
        rep = discovery.inspect(self.reg.get(plugin), self.ws)
        self.assertNotEqual(discovery.task(rep, "separate/1")["state"], "verified")
        self.assertTrue(Path(self.artifacts.path(self.source_key)).is_file())  # the input was never moved away

    def test_a_short_stem_would_drift(self):
        self.check_refused("test.short", "in sync")

    def test_a_missing_stem(self):
        self.check_refused("test.missing", "did not make the other track")

    def test_an_extra_stem(self):
        self.check_refused("test.extra", "not asked for (kazoo)")

    def test_a_stem_written_somewhere_else(self):
        self.check_refused("test.elsewhere", "where it was asked")

    def test_a_failed_run_leaves_earlier_stems_as_they_were(self):
        self.assertEqual(self.split("test.stems4", FOUR)["state"], "done")
        before = self.raw()
        self.assertEqual(self.split("test.short", FOUR)["state"], "failed")
        self.assertEqual(self.raw()["clips"], before["clips"])  # nothing marked failed, no take added


class LegacyTest(StemsCase):
    def test_speech_and_music_keep_their_tracks_and_leave_the_source_playing(self):
        st = self.run_plan([{"op": "separate/1", "clip": self.clip, "args": {"stems": ["speech", "music"]}}])
        self.assertEqual(st["state"], "done", st)
        p = self.project()
        made = self.stem_clips(p)
        self.assertEqual({k: p.track(c.track).name for k, c in made.items()}, {"speech": "Speech · interview", "music": "Music · interview"})
        self.assertEqual({k: p.track(c.track).kind for k, c in made.items()}, {"speech": "dialogue", "music": "music"})
        self.assertFalse(any(t.mute for t in p.tracks))


class SelectTest(StemsCase):
    def test_stem_needs(self):
        six, legacy = self.reg.get("test.stems6"), self.reg.get("test.split")
        self.assertTrue(select.supports(six, "separate/1", ["stem:guitar", "stem:piano"]))
        self.assertFalse(select.supports(six, "separate/1", ["stem:speech"]))
        self.assertTrue(select.supports(legacy, "separate/1", ["stem:speech", "stem:music", "stem:other"]))
        self.assertFalse(select.supports(legacy, "separate/1", ["stem:drums"]))
