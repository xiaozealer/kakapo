"""Drama 3 lines made several at a time: the setting, what the plugin's worker is asked for, and its grouping (worker.py
run_items). The batched model itself (plugins/fishaudio.drama3/drama3_batch.py) needs the model and the Apple GPU:
measured in docs/VERIFIED.md."""
import json
import os
import unittest
from unittest import mock

from kakapo import config
from tests.helpers import WorkspaceCase, clip, speech_engine


class BatchSettingTest(unittest.TestCase):
    def test_the_batch_is_a_number_of_lines_or_the_models_own(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("KAKAPO_BATCH", None)
            self.assertIsNone(config.batch())  # the model's own default ([op.options] batch)
            for asked, got in (("1", 1), ("4", 4), ("0", None), ("x", None)):
                os.environ["KAKAPO_BATCH"] = asked
                self.assertEqual(config.batch(), got, asked)


class Drama3ManyTest(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.write_json("clone/bank/bank.json", {"W": [clip("n")]})
        self.log = os.path.join(self.ws, "asked.jsonl")

    def engine(self, **env):
        return speech_engine(self, "drama3", log=self.log, **env)

    def asked(self):
        with open(self.log) as f:
            return [json.loads(x) for x in f if '"load"' not in x]

    def test_lines_go_to_the_worker_together_with_the_batch_size(self):
        eng = self.engine()
        eng.batch = 4
        items = [{"text": t, "voice": "W", "ref_id": "n"} for t in ("One.", "Two.", "Three.")]
        got = eng.synth_many(items)
        self.assertEqual([r["cached"] for r in got], [False] * 3)
        (together,) = self.asked()
        self.assertEqual(([r["text"] for r in together["together"]], together["batch"]), (["One.", "Two.", "Three."], 4))
        self.assertTrue(all(r["cached"] for r in eng.synth_many(items)))  # made: from the cache, nothing asked
        self.assertEqual(len(self.asked()), 1)

    def test_a_batch_of_one_makes_the_lines_one_at_a_time(self):
        eng = self.engine()
        eng.batch = 1
        eng.synth_many([{"text": t, "voice": "W", "ref_id": "n"} for t in ("One.", "Two.")])
        self.assertEqual([x["req"]["text"] for x in self.asked()], ["One.", "Two."])

    def test_a_take_that_went_on_talking_is_made_again_alone(self):
        eng = self.engine(VS_STANDIN_LONG="0")  # the first seed of every line runs on
        got = eng.synth_many([{"text": t, "voice": "W", "ref_id": "n"} for t in ("One.", "Two.")])
        together, *alone = self.asked()
        self.assertEqual(len(together["together"]), 2)
        self.assertEqual([(x["req"]["text"], x["req"]["seed"]) for x in alone], [("One.", 104729), ("Two.", 104729)])  # each again, alone
        self.assertTrue(all(r["dur"] < 5 for r in got))  # the shorter take is kept


if __name__ == "__main__":
    unittest.main()
