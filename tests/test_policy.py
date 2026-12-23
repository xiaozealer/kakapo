"""runtime/policy.py: each policy against each licence shape, taint through inputs, rights on recordings, attestation,
the report and the summary. Records are plain dicts; no audio, no models."""
import unittest

from kakapo.project.model import POLICIES as PROJECT_POLICIES
from kakapo.project.model import Clip, Project, Track
from kakapo.runtime import policy
from kakapo.runtime.select import POLICIES, allowed
from tests.helpers import WorkspaceCase


def key(c):
    return c * 64


def made(k, plugin, inputs=(), name="", **lic):
    return {"key": k, "origin": "made", "plugin": plugin, "inputs": list(inputs), "name": name or f"{plugin} take",
            "licence": {"name": plugin.split(".")[-1].upper(), **lic}}


def imported(k, rights=None, inputs=(), name="rec.wav"):
    r = {"key": k, "origin": "imported", "plugin": None, "inputs": list(inputs), "name": name,
         "licence": {"outputs": "unrestricted", "commercial_use": "yes"}}
    if rights:
        r["rights"] = {"basis": rights, "note": "", "attested": "2026-12-05T10:00:00Z"}
    return r


CLEAN = dict(commercial_use="yes", outputs="unrestricted", hosted_service="yes", verified=True)
CLEAN_NOT_HOSTED = dict(commercial_use="yes", outputs="unrestricted", hosted_service="no", verified=True)
UNVERIFIED = dict(commercial_use="yes", outputs="unrestricted", hosted_service="yes", verified=False)
NONCOM = dict(commercial_use="no", outputs="non-commercial", hosted_service="no", verified=True)
NONCOM_OUT = dict(commercial_use="yes", outputs="non-commercial", hosted_service="yes", verified=True)
COND = dict(commercial_use="conditional", outputs="conditional", hosted_service="conditional", verified=True)
COND_NAMED = dict(commercial_use="conditional", outputs="conditional", hosted_service="yes", verified=True,
                  conditions=["revenue-cap", "attribution"])
ATTRIB = dict(commercial_use="yes", outputs="attribution", hosted_service="yes", verified=True)

SHAPES = {  # shape: (rule under commercial-safe or None, rule under hosted or None)
    "clean": (CLEAN, None, None),
    "clean-not-hosted": (CLEAN_NOT_HOSTED, None, "hosted-no"),
    "unverified": (UNVERIFIED, "unverified", "unverified"),
    "non-commercial": (NONCOM, "commercial-use-no", "commercial-use-no"),
    "non-commercial-outputs": (NONCOM_OUT, "outputs-non-commercial", "outputs-non-commercial"),
    "conditional": (COND, "condition-not-attested", "condition-not-attested"),
    "attribution": (ATTRIB, "outputs-restricted", "outputs-restricted"),
}


def project(takes, pol="personal", attested=None):
    """A project with one track and one clip per take key."""
    clips = {f"c{i}": Clip(id=f"c{i}", track="t1", name=f"clip {i}", takes=[k]) for i, k in enumerate(takes, 1)}
    p = Project(id="p-test01", name="Test", policy=pol, tracks=[Track(id="t1", clips=list(clips))], clips=clips)
    if attested:
        p.extra["attested"] = [{"condition": a, "attested": "2026-12-05T10:00:00Z"} for a in attested]
    return p


class PolicyTableTest(unittest.TestCase):
    def test_the_policies_are_the_same_everywhere(self):
        self.assertEqual(tuple(policy.REQUIRES), POLICIES)
        self.assertEqual(PROJECT_POLICIES, POLICIES)

    def test_each_policy_against_each_licence_shape(self):
        for shape, (lic, cs_rule, hosted_rule) in SHAPES.items():
            rec = made(key("a"), "acme.m", **lic)
            with self.subTest(shape=shape):
                self.assertIsNone(policy.check_artifact(rec, "personal"))
                for pol, want in (("commercial-safe", cs_rule), ("hosted", hosted_rule)):
                    f = policy.check_artifact(rec, pol)
                    self.assertEqual(f.rule if f else None, want, pol)
                    # the same answer as select.allowed gives when choosing
                    self.assertEqual(f is None, allowed(policy.licence_of(rec), pol), pol)

    def test_a_finding_names_the_model_rule_and_next_steps(self):
        f = policy.check_artifact(made(key("b"), "breezeblue.breeze-tts2", name="voice.wav", **NONCOM), "commercial-safe")
        self.assertEqual((f.plugin, f.model, f.rule, f.artifact, f.artifact_name), ("breezeblue.breeze-tts2", "BREEZE-TTS2",
                                                                                  "commercial-use-no", key("b"), "voice.wav"))
        self.assertIn("does not allow commercial use", f.message["en"])
        self.assertTrue(f.message["zh"])
        actions = [n["action"] for n in f.next]
        self.assertEqual(actions, ["remake", "policy"])  # attesting cannot lift a "no"
        self.assertTrue(all(n["en"].endswith(".") and n["zh"] for n in f.next))

    def test_a_conditional_licence_offers_to_attest_and_attesting_lifts_it(self):
        rec = made(key("c"), "acme.cond", **COND)
        f = policy.check_artifact(rec, "commercial-safe")
        attest = [n for n in f.next if n["action"] == "attest"]
        self.assertEqual(attest[0]["condition"], "acme.cond")
        self.assertIsNone(policy.check_artifact(rec, "commercial-safe", {"acme.cond"}))
        self.assertIsNone(policy.check_artifact(rec, "hosted", [{"condition": "acme.cond", "attested": "x"}]))

    def test_named_conditions_must_all_be_attested(self):
        rec = made(key("d"), "acme.named", **COND_NAMED)
        self.assertIsNotNone(policy.check_artifact(rec, "commercial-safe", {"acme.named:revenue-cap"}))
        self.assertIsNone(policy.check_artifact(rec, "commercial-safe", {"acme.named:revenue-cap", "acme.named:attribution"}))
        self.assertIsNone(policy.check_artifact(rec, "commercial-safe", {"acme.named"}))

    def test_an_unverified_licence_cannot_be_attested_away(self):
        f = policy.check_artifact(made(key("e"), "acme.u", **dict(COND, verified=False)), "commercial-safe", {"acme.u"})
        self.assertEqual(f.rule, "unverified")
        self.assertNotIn("attest", [n["action"] for n in f.next])

    def test_a_record_without_licence_facts_counts_as_non_commercial(self):
        rec = {"key": key("f"), "origin": "made", "plugin": "acme.x", "inputs": [], "licence": {}}
        self.assertEqual(policy.check_artifact(rec, "commercial-safe").rule, "commercial-use-no")

    def test_the_registry_manifest_wins_over_the_record(self):
        class M:  # what licence_of reads of a manifest
            id, name = "acme.m", "Acme"
            licence = policy.Licence(weights="", commercial_use="yes", outputs="unrestricted", verified=True, hosted_service="yes")
        rec = made(key("g"), "acme.m", **NONCOM)
        self.assertIsNone(policy.check_artifact(rec, "hosted", plugins=[M]))
        self.assertIsNotNone(policy.check_artifact(rec, "hosted"))

    def test_an_unknown_policy_is_refused(self):
        with self.assertRaises(ValueError):
            policy.check_artifact(made(key("a"), "acme.m", **CLEAN), "anything goes")


class RightsTest(unittest.TestCase):
    def test_unknown_rights_are_a_finding_except_under_personal(self):
        rec = imported(key("1"))
        self.assertIsNone(policy.check_artifact(rec, "personal"))
        for pol in ("commercial-safe", "hosted"):
            f = policy.check_artifact(rec, pol)
            self.assertEqual(f.rule, "rights-unknown")
            self.assertEqual(f.next[0]["action"], "rights")
            self.assertEqual(f.next[0]["artifact"], key("1"))
        for basis in ("mine", "licensed", "consent"):
            self.assertIsNone(policy.check_artifact(imported(key("1"), basis), "hosted"))
        self.assertIsNotNone(policy.check_artifact(imported(key("1"), "unknown"), "hosted"))

    def test_legacy_audio_counts_as_unknown(self):
        self.assertEqual(policy.check_artifact({"key": key("2"), "origin": "legacy"}, "commercial-safe").rule, "rights-unknown")

    def test_legacy_audio_that_names_its_model_is_that_models(self):
        class M:  # a non-commercial model the registry knows, with the catalogue id the book used
            id, name, catalogue = "fishaudio.drama3", "Drama 3", {"id": "drama3"}
            licence = policy.Licence(weights="", commercial_use="no", outputs="non-commercial", verified=True, hosted_service="no")
        rec = {"key": key("3"), "origin": "legacy", "plugin": "Drama3-mlx-4bit", "inputs": [], "name": "0001 line.wav",
               "rights": {"basis": "mine", "note": "", "attested": "2026-12-05T10:00:00Z"}}  # stated before: not a recording
        f = policy.check_artifact(rec, "commercial-safe", plugins=[M])
        self.assertEqual((f.rule, f.plugin), ("commercial-use-no", "fishaudio.drama3"))
        r = policy.check_project(project([key("3")], "commercial-safe"), {key("3"): rec}, plugins=[M])
        self.assertFalse(r["ok"])
        self.assertEqual(r["findings"][0]["plugin"], "fishaudio.drama3")
        # a model the registry does not know: an unknown licence no one has verified
        rec["plugin"] = "SomeOldModel"
        f = policy.check_artifact(rec, "commercial-safe", plugins=[M])
        self.assertEqual((f.rule, f.model), ("unverified", "SomeOldModel"))
        self.assertIsNone(policy.check_artifact(rec, "personal", plugins=[M]))

    def test_a_clip_made_from_an_unknown_recording_is_caught(self):
        src = imported(key("1"), name="interview.wav")
        clone = made(key("2"), "acme.m", inputs=[key("1")], **CLEAN)
        arts = {r["key"]: r for r in (src, clone)}
        r = policy.check_project(project([key("2")], "commercial-safe"), arts)
        self.assertFalse(r["ok"])
        (f,) = r["findings"]
        self.assertEqual((f["rule"], f["via"], f["clip"], f["artifact"], f["take"]), ("rights-unknown-input", "input", "c1", key("1"), key("2")))
        self.assertIn("Say whose recording this is before using what was made from it commercially.", f["message"]["en"])
        self.assertIn("interview.wav", f["message"]["en"])
        self.assertTrue(policy.check_project(project([key("2")], "personal"), arts)["ok"])
        src["rights"] = {"basis": "mine", "note": "", "attested": "2026-12-05T10:00:00Z"}
        self.assertTrue(policy.check_project(project([key("2")], "commercial-safe"), arts)["ok"])

    def test_the_audio_of_an_imported_video_shares_the_videos_rights(self):
        video = imported(key("v"), "licensed", name="clip.mp4")
        audio = imported(key("w"), inputs=[key("v")], name="clip.wav")
        arts = {r["key"]: r for r in (video, audio)}
        self.assertEqual(policy.rights_of(audio, arts)["basis"], "licensed")
        self.assertTrue(policy.check_project(project([key("w")], "hosted"), arts)["ok"])
        video.pop("rights")
        r = policy.check_project(project([key("w")], "hosted"), arts)
        self.assertEqual([f["artifact"] for f in r["findings"]], [key("w")])  # one finding for the one recording


class SetRightsTest(WorkspaceCase):
    def test_set_rights_writes_the_record(self):
        import numpy as np
        import soundfile as sf

        from kakapo.project.artifacts import ArtifactStore

        arts = ArtifactStore(self.ws)
        path = f"{self.ws}/a.wav"
        sf.write(path, np.zeros(1000, dtype=np.float32), 16000)
        k = arts.put(path, origin="imported")
        self.assertNotIn("rights", arts.record(k))
        rec = policy.set_rights(arts, k, "consent", "  Signed form, 5 Dec  ")
        self.assertEqual(arts.record(k)["rights"]["basis"], "consent")
        self.assertEqual(rec["rights"]["note"], "Signed form, 5 Dec")
        self.assertTrue(rec["rights"]["attested"].endswith("Z"))
        with self.assertRaises(ValueError):
            policy.set_rights(arts, k, "trust me")
        with self.assertRaises(KeyError):
            policy.set_rights(arts, key("0"), "mine")
        sf.write(path, np.ones(1000, dtype=np.float32) * 0.1, 16000)
        m = arts.put(path, origin="made", plugin="acme.m", inputs=[k])
        with self.assertRaises(ValueError):
            policy.set_rights(arts, m, "mine")
        sf.write(path, np.ones(1000, dtype=np.float32) * 0.2, 16000)
        legacy = arts.put(path, origin="legacy", plugin="IndexTTS-2.0")  # a book's narration: a model made it
        with self.assertRaises(ValueError):
            policy.set_rights(arts, legacy, "mine")
        self.assertNotIn("rights", arts.record(legacy))


class TaintTest(unittest.TestCase):
    def setUp(self):
        # a voice designed by a non-commercial model, cloned into a reference clip, which a clean model speaks from
        self.designed = made(key("1"), "breezeblue.breeze-tts2", name="designed voice.wav", **NONCOM)
        self.ref = made(key("2"), "acme.cut", inputs=[key("1")], name="voice clip.wav", **CLEAN)
        self.spoken = made(key("3"), "openbmb.voxcpm2", inputs=[key("2")], name="spoken.wav", **CLEAN)
        self.arts = {r["key"]: r for r in (self.designed, self.ref, self.spoken)}

    def test_a_clip_two_levels_from_a_non_commercial_model_is_caught(self):
        r = policy.check_project(project([key("3")], "commercial-safe"), self.arts)
        self.assertFalse(r["ok"])
        self.assertEqual(r["rule"], "inputs")
        (f,) = r["findings"]
        self.assertEqual((f["clip"], f["take"], f["artifact"], f["plugin"], f["via"]), ("c1", key("3"), key("1"), "breezeblue.breeze-tts2", "input"))
        self.assertIn("designed voice.wav", f["message"]["en"])
        self.assertIn("BREEZE-TTS2", f["message"]["en"])

    def test_the_direct_rule_looks_one_level_only(self):
        r = policy.check_project(project([key("3")], "commercial-safe"), self.arts, transitive=False)
        self.assertTrue(r["ok"])
        self.assertEqual(r["rule"], "direct")
        r = policy.check_project(project([key("2")], "commercial-safe"), self.arts, transitive=False)
        self.assertFalse(r["ok"])

    def test_a_cycle_in_inputs_ends(self):
        self.arts[key("1")]["inputs"] = [key("3")]
        r = policy.check_project(project([key("3")], "commercial-safe"), self.arts)
        self.assertEqual([(f["take"], f["artifact"]) for f in r["findings"]], [(key("3"), key("1"))])


class ReportTest(unittest.TestCase):
    def setUp(self):
        self.arts = {r["key"]: r for r in (
            made(key("a"), "openbmb.voxcpm2", **CLEAN),
            made(key("b"), "breezeblue.breeze-tts2", **NONCOM),
            made(key("c"), "acme.cond", **COND),
            imported(key("d"), name="interview.wav"))}

    def test_the_report_lists_every_finding_per_clip(self):
        p = project([key("a"), key("b"), key("c"), key("d")], "commercial-safe")
        r = policy.check_project(p, self.arts)
        self.assertEqual(r["policy"], "commercial-safe")
        self.assertEqual([(f["clip"], f["rule"]) for f in r["findings"]],
                         [("c2", "commercial-use-no"), ("c3", "condition-not-attested"), ("c4", "rights-unknown")])
        self.assertEqual(r["message"]["en"], "3 clips may not be used under the commercial-safe setting.")
        self.assertEqual(r["note"], policy.NOT_ADVICE)
        self.assertEqual(r["findings"][0]["message"]["en"],
                         "Clip clip 2 was made by BREEZE-TTS2. BREEZE-TTS2's licence does not allow commercial use.")

    def test_the_projects_attestations_are_used(self):
        p = project([key("c")], "commercial-safe", attested=["acme.cond"])
        self.assertTrue(policy.check_project(p, self.arts)["ok"])
        self.assertFalse(policy.check_project(p, self.arts, attested=[])["ok"])
        self.assertTrue(policy.check_project(p, self.arts, policy="hosted")["ok"])  # its hosting condition is attested too

    def test_personal_has_no_findings(self):
        r = policy.check_project(project(list(self.arts)), self.arts)
        self.assertEqual((r["ok"], r["findings"]), (True, []))

    def test_attest_and_withdraw(self):
        p = project([key("c")])
        policy.attest(p, ["acme.cond", "acme.cond"], when="2026-12-05T10:00:00Z")
        self.assertEqual(p.extra["attested"], [{"condition": "acme.cond", "attested": "2026-12-05T10:00:00Z"}])
        self.assertEqual(policy.withdraw(p, ["acme.cond"]), [])

    def test_the_summary(self):
        p = project([key("a"), key("b"), key("d")], "commercial-safe")
        s = policy.summary(p, self.arts)
        self.assertEqual((s["project"], s["policy"], s["rule"]), ("p-test01", "commercial-safe", "inputs"))
        self.assertEqual([m["plugin"] for m in s["models"]], ["breezeblue.breeze-tts2", "openbmb.voxcpm2"])
        breeze = s["models"][0]
        self.assertEqual(breeze["clips"], ["c2"])
        self.assertEqual(breeze["allowed"], {"personal": True, "commercial-safe": False, "hosted": False})
        self.assertEqual(breeze["licence"]["outputs"], "non-commercial")
        self.assertEqual(s["models"][1]["allowed"], {"personal": True, "commercial-safe": True, "hosted": True})
        self.assertEqual(s["sources"], [{"artifact": key("d"), "name": "interview.wav", "origin": "imported",
                                         "rights": {"basis": "unknown", "note": "", "attested": None}, "clips": ["c3"]}])
        self.assertEqual(s["uses"]["personal"]["ok"], True)
        self.assertEqual(s["uses"]["commercial-safe"]["clips"], ["c2", "c3"])
        self.assertEqual(s["uses"]["hosted"]["findings"], 2)
        self.assertEqual(s["note"], policy.NOT_ADVICE)


if __name__ == "__main__":
    unittest.main()
