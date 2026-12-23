"""On what basis a voice made from someone's recording is used: kept with the voice in its bank (tts/banks.py), asked by
the four ways a voice is made from a recording (an upload, a recording split into speakers, a bank built from an
audiobook, a bank file loaded), shown and changed in the studio, carried in a bank file, and counted by the licence check
(runtime/policy.py) as an unstated recording is. Stand-in workers only; no audio of anyone, no models."""
import json
import os
import re
import sys
import time
import unittest
import zipfile
from unittest import mock

from kakapo.project.artifacts import ArtifactStore
from kakapo.project.model import Clip, Project, Track
from kakapo.runtime import policy
from kakapo.studio.page import read_page
from kakapo.tts import banks
from tests.helpers import WorkspaceCase, clip, speech_engine

try:
    import fastapi  # noqa: F401
    import httpx  # noqa: F401
    HAVE_WEB = True
except ImportError:
    HAVE_WEB = False

HERE = os.path.dirname(os.path.abspath(__file__))
FAKE = [sys.executable, os.path.join(HERE, "fake_worker.py")]
WHEN = "2026-12-06T10:00:00Z"


class StorageTest(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.write_json("clone/bank/bank.json", {"NARRATOR": [clip("n1")], "阿明": [clip("m1")]})
        self.write_json("studio/custom/voice_cards.json", {"Echo": {"designed": {"description": "a calm voice"}}})
        self.write_json("studio/custom/voices.json", {"老周": [clip("z1")], "阿明": [clip("m2")], "Echo": [clip("e1")]})

    def test_every_voice_reads_not_stated_until_it_is_stated(self):
        self.assertEqual(banks.voice_names(self.ws, "default"), ["NARRATOR", "阿明", "老周", "Echo"])
        r = banks.rights(self.ws, "default")
        self.assertEqual(r["老周"], {"basis": "unknown", "note": "", "attested": None})
        self.assertEqual(r["Echo"]["basis"], "designed")  # no one's recording: never asked
        banks.set_rights(self.ws, "default", ["老周", "NARRATOR"], "consent", " signed form in the drawer ", when=WHEN)
        r = banks.rights(self.ws, "default")
        self.assertEqual(r["老周"], {"basis": "consent", "note": "signed form in the drawer", "attested": WHEN})
        self.assertEqual((r["NARRATOR"]["basis"], r["阿明"]["basis"]), ("consent", "unknown"))
        # kept beside the bank's other facts, which stay as they were
        meta = banks.read_meta(self.ws, "default")
        self.assertEqual((meta["audiobook"], sorted(meta["rights"])), (True, ["NARRATOR", "老周"]))

    def test_saying_nothing_never_takes_back_what_was_said(self):
        banks.set_rights(self.ws, "default", ["老周"], "mine", when=WHEN)
        banks.set_rights(self.ws, "default", ["老周", "阿明"], "unknown", "more takes", keep_stated=True)
        r = banks.rights(self.ws, "default")
        self.assertEqual((r["老周"]["basis"], r["阿明"]), ("mine", {"basis": "unknown", "note": "more takes", "attested": r["阿明"]["attested"]}))
        banks.set_rights(self.ws, "default", ["老周"], "unknown")  # taken back on purpose
        self.assertEqual(banks.rights(self.ws, "default")["老周"]["basis"], "unknown")
        self.assertNotIn("老周", banks.read_meta(self.ws, "default")["rights"])

    def test_bad_values_are_refused_and_a_deleted_voice_is_forgotten(self):
        with self.assertRaises(ValueError):
            banks.set_rights(self.ws, "default", ["老周"], "stolen")
        with self.assertRaises(ValueError):
            banks.set_rights(self.ws, "default", ["老周"], "mine", "x" * 2001)
        banks.set_rights(self.ws, "default", ["老周"], "licensed")
        banks.forget_rights(self.ws, "default", "老周")
        self.assertEqual(banks.rights(self.ws, "default")["老周"]["basis"], "unknown")
        # a hidden audiobook voice is not offered, so it is not listed
        banks.write_meta(self.ws, "default", {**banks.read_meta(self.ws, "default"), "removed": ["NARRATOR"]})
        self.assertNotIn("NARRATOR", banks.rights(self.ws, "default"))

    def test_a_bank_file_carries_what_was_stated(self):
        banks.create(self.ws, "one")
        self.write_json("studio/banks/one/voices.json", {})
        audio = os.path.join(self.ws, "a.wav")
        with open(audio, "wb") as f:
            f.write(b"RIFF")
        voices = {"甲": [{"id": "a1", "audio": audio}], "乙": [{"id": "b1", "audio": audio}], "丙": [{"id": "c1", "audio": audio}]}
        rights = {"甲": {"basis": "licensed", "note": "contract 7", "attested": WHEN}, "乙": {"basis": "unknown", "note": "", "attested": None},
                  "丙": {"basis": "designed"}}
        out = os.path.join(self.ws, "one.zip")
        banks.export_zip(self.ws, "one", voices, {}, None, out, rights=rights)
        with zipfile.ZipFile(out) as z:
            self.assertEqual(json.loads(z.read("bank.json"))["rights"], {"甲": rights["甲"]})  # only stated bases go with the file
        loaded = banks.import_zip(self.ws, out)
        r = banks.rights(self.ws, loaded)
        self.assertEqual((r["甲"], r["乙"]["basis"], r["丙"]["basis"]), (rights["甲"], "unknown", "unknown"))
        # a basis given when loading is stated for the voices the file leaves unstated
        r = banks.rights(self.ws, banks.import_zip(self.ws, out, basis="consent", note="emails kept"))
        self.assertEqual((r["甲"]["basis"], r["乙"]["basis"], r["乙"]["note"], r["丙"]["basis"]), ("licensed", "consent", "emails kept", "consent"))
        # a file from before rights were kept still loads
        old = os.path.join(self.ws, "old.zip")
        with zipfile.ZipFile(out) as z, zipfile.ZipFile(old, "w") as w:
            for i in z.infolist():
                data = z.read(i.filename)
                if i.filename == "bank.json":
                    d = json.loads(data)
                    d.pop("rights")
                    d["rights"] = {"甲": {"basis": "stolen"}}  # and a basis that is not one is not taken
                    data = json.dumps(d).encode()
                w.writestr(i.filename, data)
        self.assertEqual({v["basis"] for v in banks.rights(self.ws, banks.import_zip(self.ws, old)).values()}, {"unknown"})


def speech_project(clips, pol="commercial-safe"):
    cs = {cid: Clip(id=cid, track="t1", kind="speech", name=cid, takes=[take], payload=payload) for cid, take, payload in clips}
    return Project(id="p-voice01", name="Voices", policy=pol, tracks=[Track(id="t1", clips=list(cs))], clips=cs)


class LicenceCheckTest(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.arts = {
            "k1": {"key": "k1", "origin": "legacy", "plugin": None, "args": {"voice": "阿明"}, "name": "line 1"},  # a book's line
            "k2": {"key": "k2", "origin": "legacy", "plugin": None, "args": {"voice": "老周"}, "name": "line 2"},
            "k3": {"key": "k3", "origin": "legacy", "plugin": None, "args": {}, "name": "line 3",
                   "rights": {"basis": "mine", "note": "", "attested": WHEN}},
        }
        for r in self.arts.values():  # stated: what is checked here is the voice, not the recording
            r.setdefault("rights", {"basis": "mine", "note": "", "attested": WHEN})
        self.p = speech_project([("c1", "k1", {}), ("c2", "k2", {}), ("c3", "k3", {"voice": {"name": "Echo", "refs": []}})])
        self.voices = {"阿明": {"basis": "unknown", "note": "", "attested": None}, "老周": {"basis": "mine", "note": "", "attested": WHEN},
                       "Echo": {"basis": "designed", "note": "", "attested": None}}

    def test_a_voice_whose_basis_is_not_stated_is_a_finding_where_rights_are_required(self):
        rep = policy.check_project(self.p, self.arts, voices=self.voices)
        self.assertFalse(rep["ok"])
        (f,) = rep["findings"]
        self.assertEqual((f["rule"], f["via"], f["voice"], f["clip"], f["take"]), ("voice-rights-unknown", "voice", "阿明", "c1", "k1"))
        self.assertEqual([n["action"] for n in f["next"]], ["voice", "policy"])
        self.assertEqual(f["next"][0]["voice"], "阿明")
        self.assertIn("阿明", f["message"]["en"])
        self.assertTrue(f["message"]["zh"])
        self.assertTrue(policy.check_project(self.p, self.arts, policy="personal", voices=self.voices)["ok"])  # private study: fine
        self.assertFalse(policy.check_project(self.p, self.arts, policy="hosted", voices=self.voices)["ok"])
        self.assertTrue(policy.check_project(self.p, self.arts, voices={**self.voices, "阿明": {"basis": "consent"}})["ok"])
        self.assertTrue(policy.check_project(self.p, self.arts, voices={})["ok"])  # a voice the bank does not have: nothing to say

    def test_the_payload_names_the_voice_before_the_take_record(self):
        p = speech_project([("c1", "k1", {"voice": {"name": "老周", "refs": []}})])
        self.assertTrue(policy.check_project(p, self.arts, voices=self.voices)["ok"])
        self.assertEqual(policy.voice_of(p.clips["c1"], self.arts), "老周")

    def test_the_summary_lists_the_voices_and_counts_them_under_each_use(self):
        s = policy.summary(self.p, self.arts, voices=self.voices)
        self.assertEqual([(v["voice"], v["rights"]["basis"], v["clips"]) for v in s["voices"]],
                         [("Echo", "designed", ["c3"]), ("老周", "mine", ["c2"]), ("阿明", "unknown", ["c1"])])
        self.assertEqual((s["uses"]["personal"]["ok"], s["uses"]["commercial-safe"]["clips"]), (True, ["c1"]))

    def test_by_default_the_workspace_bank_in_use_is_read(self):
        self.write_json("clone/bank/bank.json", {"阿明": [clip("m1")], "老周": [clip("z1")]})
        store = ArtifactStore(self.ws)
        src = os.path.join(self.ws, "x.wav")
        with open(src, "wb") as f:
            f.write(b"RIFFline")
        k = store.put(src, name="line.wav", origin="imported", args={"voice": "阿明"})
        policy.set_rights(store, k, "mine")
        p = speech_project([("c1", k, {})])
        rep = policy.check_project(p, store)
        self.assertEqual([f["rule"] for f in rep["findings"]], ["voice-rights-unknown"])
        banks.set_rights(self.ws, "default", ["阿明"], "licensed")
        self.assertTrue(policy.check_project(p, store)["ok"])
        self.assertEqual(policy.summary(p, store)["voices"][0]["rights"]["basis"], "licensed")


@unittest.skipUnless(HAVE_WEB, "needs fastapi and httpx")
class RoutesTest(WorkspaceCase):
    """The four ways a voice is made from a recording, through the studio's API with the tests' stand-in workers."""

    def setUp(self):
        super().setUp()
        import numpy as np
        import soundfile as sf
        from fastapi.testclient import TestClient

        from kakapo.studio import server

        os.environ.pop("KAKAPO_BANK", None)
        self.write_json("clone/bank/bank.json", {"NARRATOR": [clip("n1")], "阿明": [clip("m1")]})
        self.write_json("clone/bank/voice_cards.json", {"NARRATOR": {"profile": {}, "sound": {}, "reserved": True}, "阿明": {"profile": {}, "sound": {}}})
        self.wav = os.path.join(self.ws, "rec.wav")
        sf.write(self.wav, 0.1 * np.sin(np.arange(6 * 16000) * 0.06), 16000)  # a tone: no one's voice
        self.engine = speech_engine(self, start=True)
        self.no_llm = mock.patch.multiple(server.llm, ready=lambda: False, ensure=mock.Mock(side_effect=RuntimeError("no LLM")), unload=mock.Mock())
        self.no_llm.start()
        fake = lambda name: [sys.executable, os.path.join(HERE, name)]  # noqa: E731
        self.client = TestClient(server.create_app(self.engine, builder=fake("fake_addvoice.py"), splitter=fake("fake_speakers.py"),
                                                   bank_builder=fake("fake_buildbank.py")))

    def tearDown(self):
        self.client.close()
        self.no_llm.stop()
        self.engine.close()
        super().tearDown()

    def wait(self, url, until=("running",)):
        for _ in range(500):
            st = self.client.get(url).json()
            if st["state"] not in until:
                return st
            time.sleep(0.02)
        self.fail(f"{url} did not finish")

    def upload(self, name, **form):
        with open(self.wav, "rb") as f:
            r = self.client.post("/api/voices/upload", data={"name": name, **form}, files=[("files", ("take.wav", f, "audio/wav"))])
        return r

    def rights(self):
        return {v["name"]: v["rights"] for v in self.client.get("/api/info").json()["voices"]}

    def test_save_exact_reference_and_choose_default_are_separate(self):
        with open(self.wav, "rb") as f:
            source = self.client.post("/api/reference/upload", files={"file": ("test.wav", f, "audio/wav")}).json()["key"]
        selection = {"source": source, "start_s": .5, "end_s": 5.25}
        key = self.client.post("/api/reference/select", json=selection).json()["key"]
        bank = self.engine.bank_name
        args = dict(selection, name="Speaker", key=key, bank=bank, basis="consent")
        route = "/api/voice/save-reference"
        self.assertEqual(self.client.post(route, json=dict(args, bank="changed")).status_code, 409)
        self.assertEqual(self.client.post(route, json=dict(args, key=source)).status_code, 409)
        self.assertNotIn("Speaker", self.engine.bank)
        saved = self.client.post(route, json=args)
        self.assertEqual(saved.status_code, 200, saved.text)
        first = saved.json()["ref_id"]
        self.assertEqual(self.engine.pick_ref("Speaker")["dur"], 4.75)
        self.assertEqual(self.rights()["Speaker"]["basis"], "consent")
        args.update(key=source, start_s=0, end_s=6)
        second = self.client.post(route, json=args).json()["ref_id"]
        self.assertEqual(self.engine.pick_ref("Speaker")["id"], first)
        self.assertEqual(self.client.post("/api/voice/standing", json={"voice": "Speaker", "ref_id": second}).status_code, 200)
        self.assertEqual(self.engine.pick_ref("Speaker")["id"], second)
        self.assertEqual(self.client.get(f"/api/artifacts/{key}/audio").status_code, 200)

    def test_an_upload_keeps_its_basis_and_it_can_be_changed(self):
        self.assertEqual(self.upload("老周", basis="stolen").status_code, 400)
        self.assertEqual(self.upload("老周", basis="mine", note="x" * 2001).status_code, 400)
        st = self.wait(f"/api/voices/upload/{self.upload('老周', basis='consent', note='form 12').json()['job']}")
        self.assertEqual(st["state"], "done")
        r = self.rights()
        self.assertEqual((r["老周"]["basis"], r["老周"]["note"], r["阿明"]["basis"]), ("consent", "form 12", "unknown"))
        # more clips without a word about it: what was said stays
        self.wait(f"/api/voices/upload/{self.upload('老周').json()['job']}")
        self.assertEqual(self.rights()["老周"]["basis"], "consent")
        # Not stated never blocks making a voice
        self.wait(f"/api/voices/upload/{self.upload('小李').json()['job']}")
        self.assertEqual(self.rights()["小李"]["basis"], "unknown")
        # changed later; an unknown voice, a designed voice and a bad basis are refused
        ok = self.client.post("/api/voice/rights", json={"voice": "阿明", "basis": "licensed", "note": "contract"}).json()
        self.assertEqual((ok["rights"]["basis"], self.rights()["阿明"]["note"]), ("licensed", "contract"))
        self.assertEqual(self.client.post("/api/voice/rights", json={"voice": "nobody", "basis": "mine"}).status_code, 404)
        self.assertEqual(self.client.post("/api/voice/rights", json={"voice": "阿明", "basis": "stolen"}).status_code, 400)
        self.write_json("studio/custom/voice_cards.json", {"小李": {"designed": {"description": "calm"}}})
        self.assertEqual(self.client.post("/api/voice/rights", json={"voice": "小李", "basis": "mine"}).status_code, 400)
        self.assertEqual(self.rights()["小李"]["basis"], "designed")
        # a deleted voice is forgotten: a new one of that name starts unstated
        self.assertEqual(self.client.delete("/api/voices/老周").json()["how"], "deleted")
        self.wait(f"/api/voices/upload/{self.upload('老周').json()['job']}")
        self.assertEqual(self.rights()["老周"]["basis"], "unknown")

    def test_speakers_of_a_recording_get_the_basis_given(self):
        with open(self.wav, "rb") as f:
            job = self.client.post("/api/voices/split", data={"basis": "consent", "note": "they agreed"}, files=[("files", ("talk.wav", f, "audio/wav"))]).json()["job"]
        st = self.wait(f"/api/voices/split/{job}")
        self.assertEqual(st["state"], "choose")
        self.assertNotIn("note", st)
        self.assertEqual(self.client.post(f"/api/voices/split/{job}", json={"S01": {"name": "甲", "basis": "stolen"}}).status_code, 400)
        self.assertTrue(self.client.post(f"/api/voices/split/{job}", json={"S01": {"name": "甲"}, "S02": {"name": "乙", "basis": "licensed", "note": ""}}).json()["ok"])
        self.assertEqual(self.wait(f"/api/voices/split/{job}")["state"], "done")
        r = self.rights()
        self.assertEqual((r["甲"]["basis"], r["甲"]["note"], r["乙"]["basis"]), ("consent", "they agreed", "licensed"))
        with open(self.wav, "rb") as f:
            self.assertEqual(self.client.post("/api/voices/split", data={"basis": "x"}, files=[("files", ("t.wav", f, "audio/wav"))]).status_code, 400)

    def build(self, name, n=2, **form):
        files = [("files", (f"{k + 1}.wav", open(self.wav, "rb"), "audio/wav")) for k in range(n)]
        try:
            return self.client.post("/api/banks/build", data={"name": name, **form}, files=files or None)
        finally:
            for _, (_, f, _) in files:
                f.close()

    def test_a_bank_built_from_an_audiobook_and_a_continued_build_keep_the_basis(self):
        self.assertEqual(self.build("新书", basis="nope").status_code, 400)
        self.assertTrue(self.build("新书", basis="licensed", note="the publisher's licence").json()["ok"])
        self.assertEqual(self.wait("/api/banks/build")["state"], "done")
        r = banks.rights(self.ws, "新书")
        self.assertEqual({v: x["basis"] for v, x in r.items()}, {"NARRATOR": "licensed", "角色2": "licensed"})
        self.assertFalse(os.path.exists(os.path.join(self.ws, "studio/builds/新书.rights.json")))
        # stopped and continued without saying it again: the basis it was started with
        self.assertTrue(self.build("slow book", basis="mine").json()["ok"])
        for _ in range(200):  # until its process has started: a stop asked before that stops nothing (a busy machine)
            if self.client.post("/api/banks/build/cancel").json()["cancelled"]:
                break
            time.sleep(0.01)
        self.assertEqual(self.wait("/api/banks/build")["state"], "cancelled")
        self.assertTrue(self.build("slow book", n=0).json()["ok"])
        self.assertEqual(self.wait("/api/banks/build")["state"], "done")
        self.assertEqual({x["basis"] for x in banks.rights(self.ws, "slow book").values()}, {"mine"})
        # none given: built all the same, Not stated
        self.assertTrue(self.build("plain", n=1).json()["ok"])
        self.assertEqual(self.wait("/api/banks/build")["state"], "done")
        self.assertEqual({x["basis"] for x in banks.rights(self.ws, "plain").values()}, {"unknown"})

    def test_a_saved_bank_carries_its_bases_and_loading_says_how_many_are_not_stated(self):
        self.client.post("/api/banks", json={"name": "one"})
        self.wait(f"/api/voices/upload/{self.upload('老周', basis='mine').json()['job']}")
        self.wait(f"/api/voices/upload/{self.upload('小李').json()['job']}")
        saved = self.client.get("/api/bank/export")
        with zipfile.ZipFile(__import__("io").BytesIO(saved.content)) as z:
            self.assertEqual(list(json.loads(z.read("bank.json"))["rights"]), ["老周"])
        loaded = self.client.post("/api/banks/import", files={"file": ("one.voicebank.zip", saved.content, "application/zip")}).json()
        self.assertEqual((loaded["bank"]["current"], loaded["unstated"]), ("one 2", 1))
        self.assertEqual({v: x["basis"] for v, x in self.rights().items()}, {"老周": "mine", "小李": "unknown"})
        loaded = self.client.post("/api/banks/import", data={"basis": "consent"}, files={"file": ("one.voicebank.zip", saved.content, "application/zip")}).json()
        self.assertEqual(loaded["unstated"], 0)
        self.assertEqual({v: x["basis"] for v, x in self.rights().items()}, {"老周": "mine", "小李": "consent"})
        self.assertEqual(self.client.post("/api/banks/import", data={"basis": "x"}, files={"file": ("one.zip", saved.content, "application/zip")}).status_code, 400)


class PageTest(unittest.TestCase):
    """The page asks for the basis where a voice is made from a recording, and shows and changes it (index.html only)."""

    @classmethod
    def setUpClass(cls):
        cls.src = read_page()
        cls.zh = json.loads(re.search(r'<script type="application/json" id="i18n">(.*?)</script>', cls.src, re.S).group(1))["zh"]

    def sheet(self, sid):
        return self.src[self.src.index(f'<dialog id="{sid}"'):self.src.index("</dialog>", self.src.index(f'<dialog id="{sid}"'))]

    def test_the_add_and_build_sheets_ask_with_the_scheme_of_project_recordings(self):
        for sid, sel in (("addsheet", "addbasis"), ("buildsheet", "buildbasis")):
            s = self.sheet(sid)
            self.assertIn(f'<select class="field basis" name="basis" id="{sel}"', s)
            self.assertIn('name="note" ', s)
            self.assertIn('placeholder="Who recorded it, the licence, where the consent is kept"', s)
        self.assertIn("The narrator's voice belongs to the narrator", self.sheet("buildsheet"))
        self.assertIn("Object.entries(PJ_BASIS())", self.src[self.src.index("function fillBasis"):])  # one scheme, not a second
        self.assertIn('basis: $("addbasis").value || "unknown", note: $("addnote").value', self.src)  # each speaker found

    def test_the_voice_shows_and_changes_its_basis(self):
        self.assertIn('<div class="sh-body" id="mrights"></div>', self.sheet("refsheet"))
        self.assertIn("fillRights(voice);", self.src)
        self.assertIn('api("/api/voice/rights", {voice, basis, note})', self.src)
        self.assertIn('t("basis not stated")', self.src)
        self.assertIn('if (n.action === "voice" && n.voice)', self.src)
        self.assertIn('"1 voice: on what basis it is used is not stated"', self.src)  # a loaded bank's toast
        for k in ("Whose Voice", "Whose Voices", "basis not stated", "Designed", "Say whose voice…", "You said this voice is: {basis}.",
                  "{n} voices: on what basis they are used is not stated", "Whose voice: {basis}"):
            self.assertTrue(self.zh.get(k, "").strip(), k)


if __name__ == "__main__":
    unittest.main()
