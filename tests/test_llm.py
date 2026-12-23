import json
import unittest
from unittest import mock

from kakapo import llm


class AskTest(unittest.TestCase):
    def call(self, replies):
        sent = []

        def complete(prompt, schema, max_tokens=800, timeout=1200):
            sent.append({"prompt": prompt, "schema": schema, "max_tokens": max_tokens})
            r = replies.pop(0)
            if isinstance(r, Exception):
                raise r
            return r, {"prompt_tokens": 10, "completion_tokens": 5}

        with mock.patch.object(llm.llm_builtin, "complete", complete):
            out = llm.ask("问题", llm.obj({"a": {"type": "string"}}), max_tokens=100)
        return out, sent

    def test_answer_follows_the_schema_request(self):
        before = dict(llm.STATS)
        out, sent = self.call(['{"a": "好"}'])
        self.assertEqual(out, {"a": "好"})
        self.assertEqual((sent[0]["prompt"], sent[0]["max_tokens"], sent[0]["schema"]["required"]), ("问题", 100, ["a"]))
        self.assertEqual((llm.STATS["calls"] - before["calls"], llm.STATS["completion_tokens"] - before["completion_tokens"]), (1, 5))

    def test_cut_off_answer_is_retried_with_twice_the_tokens(self):
        out, sent = self.call(['{"a": "很长的回答被截', '{"a": "完整"}'])
        self.assertEqual(out, {"a": "完整"})
        self.assertEqual([s["max_tokens"] for s in sent], [100, 200])

    def test_failed_call_is_retried_and_then_given_up(self):
        out, sent = self.call([TimeoutError("too slow"), '{"a": "好"}'])
        self.assertEqual((out, len(sent)), ({"a": "好"}, 2))
        with self.assertRaises(TimeoutError):
            self.call([TimeoutError("too slow")] * 3)

    def test_a_model_that_cannot_run_is_not_asked_three_times(self):
        replies = [llm.llm_builtin.Unavailable("there is no chat model"), '{"a": "好"}']
        with self.assertRaises(llm.llm_builtin.Unavailable):
            self.call(replies)
        self.assertEqual(len(replies), 1)


class WrappedAnswerTest(unittest.TestCase):
    """An answer that does not keep to the JSON schema: it is found and fitted, as far as it can be."""
    ITEM = llm.obj({"name": {"type": "string"}, "speaker": {"type": "string", "enum": ["A", "NARRATOR"]},
                    "mood": {"type": "string", "enum": ["neutral", "happy"]}})

    def ask(self, replies, schema):
        sent = []

        def complete(prompt, schema, max_tokens=800, timeout=1200):
            sent.append(prompt)
            return replies.pop(0), {}

        with mock.patch.object(llm.llm_builtin, "complete", complete):
            return llm.ask("问题", schema, max_tokens=100), sent

    def test_wrapped_json_is_found(self):
        self.assertEqual(llm.parse_json('```json\n{"a": 1}\n```'), {"a": 1})  # a fence
        self.assertEqual(llm.parse_json('<think>who speaks here...</think>\n{"a": 1}'), {"a": 1})  # a thinking model
        self.assertEqual(llm.parse_json('Here is the JSON: {"a": {"b": "}"}} Hope that helps.'), {"a": {"b": "}"}})  # words around it
        with self.assertRaises(json.JSONDecodeError):
            llm.parse_json("I cannot help with that.")

    def test_values_are_fitted_to_the_schema(self):
        p = []
        got = llm.conform({"name": "Tom", "speaker": " a ", "mood": "Happy"}, self.ITEM, problems=p)
        self.assertEqual((got, p), ({"name": "Tom", "speaker": "A", "mood": "happy"}, []))  # case and spaces
        sch = llm.obj({"choice": {"type": "integer", "minimum": 1, "maximum": 5}, "pitch": {"type": "integer"}})
        self.assertEqual(llm.conform({"choice": "9", "pitch": "-12.4"}, sch, problems=[]), {"choice": 5, "pitch": -12})

    def test_a_line_that_does_not_fit_is_dropped_and_the_others_kept(self):
        schema = llm.obj({"0": self.ITEM, "1": self.ITEM, "2": self.ITEM})
        out, sent = self.ask(['{"0": {"name": "Tom", "speaker": "A", "mood": "happy"}, "1": {"name": "Ann", "speaker": "B", "mood": "happy"},'
                              ' "2": {"name": "x", "speaker": "NARRATOR", "mood": "excited"}}'], schema)
        self.assertEqual(list(out), ["0"])  # line 1's speaker and line 2's mood are not choices: the caller falls back for them
        self.assertEqual(len(sent), 1)

    def test_an_answer_that_cannot_be_used_is_asked_again_saying_why(self):
        schema = llm.obj({"ranking": {"type": "array", "items": {"type": "string", "enum": ["A", "B"]}, "minItems": 2}, "why": {"type": "string"}})
        out, sent = self.ask(['{"ranking": ["A", "Z"], "why": "w"}', '{"ranking": ["B", "A"], "why": "w"}'], schema)
        self.assertEqual(out, {"ranking": ["B", "A"], "why": "w"})
        self.assertIn("did not fit", sent[1])
        self.assertIn("not one of the choices", sent[1])
        with self.assertRaises(ValueError):
            self.ask(['{"why": "w"}'] * 3, schema)


if __name__ == "__main__":
    unittest.main()
