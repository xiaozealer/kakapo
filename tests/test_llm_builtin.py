"""The chat model, which the studio runs itself: how llm.ask reaches it, its folder, and the studio's endpoints for it.
No weights are loaded here: the model's thread runs stand-ins for loading and answering.

RealModelTest loads a real model when KAKAPO_TEST_LLM names its folder, and compares its answers with reference
answers: KAKAPO_TEST_LLM_REQUESTS (JSON lines: key, job, prompt, schema, max_tokens) and KAKAPO_TEST_LLM_ANSWERS
(JSON lines: key, answer), e.g. the held-out requests of the studio's fine-tune and its answers under vLLM."""
import importlib.util
import json
import os
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from kakapo import config, director_profile, llm, llm_builtin, llm_providers, memory
from tests.helpers import WorkspaceCase, clip, speech_engine

HAVE_WEB = bool(importlib.util.find_spec("fastapi") and importlib.util.find_spec("httpx"))
SCHEMA = llm.obj({"a": {"type": "string"}})


def model_folder(ws, name, parent="work/models/chat"):
    """An empty stand-in for a chat model's folder (the files a model folder is known by)."""
    d = Path(ws) / parent / name
    d.mkdir(parents=True)
    for f in ("config.json", "tokenizer.json", "model.safetensors"):
        (d / f).write_text("{}")
    return d.resolve()


def test_multimodal_profile_binds_the_separate_encoder(tmp_path):
    folder = model_folder(tmp_path, "assistant")
    (folder / "audio").mkdir()
    encoder = folder / "audio/model.safetensors"
    encoder.write_bytes(b"first")
    files = director_profile.fingerprint(folder)
    assert "audio/model.safetensors" in files
    (folder / director_profile.PROFILE).write_text(json.dumps(dict(version=1, files=files, tasks={"assistant/1": True})))
    assert director_profile.supports(folder, "assistant/1")
    encoder.write_bytes(b"replacement")
    assert not director_profile.supports(folder, "assistant/1")
    (folder / "model.safetensors").unlink()
    assert director_profile.identity(folder) is None


class CacheTest(unittest.TestCase):
    def test_long_scene_queue_cannot_accumulate_unbounded_idle_buffers(self):
        mx = mock.Mock()
        with mock.patch.object(llm_builtin, "_QUEUE") as requests:
            requests.empty.return_value = False
            mx.get_cache_memory.return_value = 128 * 2 ** 20
            llm_builtin._release_buffers(mx)
            mx.clear_cache.assert_not_called()
            mx.get_cache_memory.return_value = 2 ** 30
            llm_builtin._release_buffers(mx)
            mx.clear_cache.assert_called_once()
            mx.get_cache_memory.return_value = 10
            requests.empty.return_value = True
            llm_builtin._release_buffers(mx)
            self.assertEqual(mx.clear_cache.call_count, 2)


class EveryStepTest(unittest.TestCase):
    def test_casting_asks_the_same_model(self):
        from kakapo.casting import cast as casting

        cards = {v: {"profile": {"gender": "男", "age": "中年", "identity": v, "personality": ["稳"], "speech": "平"}, "sound": {}} for v in ("A", "B")}
        lines = [{"label": "老周", "voice": "NARRATOR", "text": "走吧。"}]

        def complete(prompt, schema, max_tokens=800, timeout=1200):
            answer = {"ranking": ["B", "A"], "why": "合适"} if "ranking" in schema["properties"] else \
                {"gender": "男", "age": "中年", "identity": "船工", "personality": ["沉稳"], "speech": "平和", "summary": "老船工"}
            return json.dumps(answer, ensure_ascii=False), {"prompt_tokens": 1, "completion_tokens": 1}

        with mock.patch.object(llm_builtin, "complete", complete):
            self.assertEqual(casting.cast(lines, cards, log=lambda m: None)["老周"]["voice"], "B")

    def test_no_server_and_no_other_program_is_involved(self):
        import kakapo.config as c

        self.assertFalse([name for name in ("llm_url", "find_llm", "lms", "llm_model", "llm_backend") if hasattr(c, name)])
        self.assertFalse([name for name in ("served", "server_up", "ensure_server", "available") if hasattr(llm, name)])
        with mock.patch.object(llm_builtin, "load") as load:
            llm.ensure()
        load.assert_called_once()


class SettingsTest(WorkspaceCase):
    def env(self, **extra):
        env = mock.patch.dict(os.environ, extra)
        env.start()
        self.addCleanup(env.stop)
        if "KAKAPO_LLM_PATH" not in extra:
            os.environ.pop("KAKAPO_LLM_PATH", None)

    def test_the_model_is_the_last_by_name_of_the_folders_in_the_workspace(self):
        self.env()
        self.assertEqual((config.llm_path(), config.llm_folders(), llm.ready()), (None, [], False))
        self.assertIn("no chat model in", llm_builtin.problem())
        old, new = model_folder(self.ws, "director-0.8b-ep6"), model_folder(self.ws, "director-0.8b-ep8")
        (Path(self.ws) / "work/models/chat/notes").mkdir()  # not a model
        self.assertEqual((config.llm_path(), config.llm_folders()), (new, [old, new]))

    def test_the_model_chosen_in_the_studio_is_the_command_lines_too(self):
        self.env()
        model_folder(self.ws, "in-the-folder")
        mine = model_folder(self.ws, "chosen", "elsewhere/models")
        self.write_json("studio/custom/settings.json", {"llm_path": str(mine), "speech": "voxcpm2"})
        self.assertEqual((config.llm_chosen(), config.llm_path()), (mine, mine))
        with mock.patch.dict(os.environ, {"KAKAPO_LLM_PATH": str(Path(self.ws) / "work/models/chat/in-the-folder")}):  # the setting wins
            self.assertEqual(config.llm_path().name, "in-the-folder")

    def test_a_folder_set_elsewhere_is_offered_with_the_checkpoints_beside_it(self):
        mine, beside = model_folder(self.ws, "ep6", "elsewhere/models"), model_folder(self.ws, "ep7", "elsewhere/models")
        own = model_folder(self.ws, "stock")
        self.env(KAKAPO_LLM_PATH=str(mine))
        self.assertEqual(config.llm_path(), mine)
        self.assertEqual(config.llm_folders(), [mine, beside, own])

    def test_why_the_model_cannot_run(self):
        self.env(KAKAPO_LLM_PATH=os.path.join(self.ws, "nowhere"))
        self.assertIn("is not a chat model's folder", llm_builtin.problem())
        folder = model_folder(self.ws, "m")
        with mock.patch.object(llm_builtin.importlib.util, "find_spec", lambda name: None):
            self.assertIn("xgrammar" if llm_builtin.engine() == "mlx" else "Set up Kakapo Director", llm_builtin.problem(folder))
        with mock.patch.object(llm_builtin.importlib.util, "find_spec", lambda name: object()):
            self.assertEqual(llm_builtin.problem(folder), "")
        self.assertEqual(llm_builtin.need_gb(folder), llm_builtin.WORKING_GB)  # its (empty) weights plus working memory

    def test_the_backend_decides_what_runs_it(self):
        with mock.patch.dict(os.environ, {"KAKAPO_BACKEND": "cuda"}):  # an NVIDIA GPU, or no GPU: PyTorch
            self.assertEqual((llm_builtin.engine(), llm_builtin.PACKAGES[llm_builtin.engine()]), ("torch", ("torch", "transformers", "xgrammar")))
        with mock.patch.dict(os.environ, {"KAKAPO_BACKEND": "mlx"}):
            self.assertEqual(llm_builtin.engine(), "mlx")


class StandIn:
    """Stand-ins for loading and answering on the model's thread (no weights): answers are {"a": the prompt}."""

    def __init__(self, case, answer=None):
        self.busy, self.most, self.threads, self.loads = 0, 0, set(), []
        self.answer = answer or (lambda prompt, schema: {"a": prompt})

        def read(path):
            self.loads.append(path)
            return dict(engine="stand-in", model=object()), "stand-in"

        def answer_(prompt, schema, max_tokens, deadline):
            self.busy += 1
            self.most = max(self.most, self.busy)
            self.threads.add(threading.current_thread().name)
            time.sleep(0.01)
            self.busy -= 1
            return json.dumps(self.answer(prompt, schema), ensure_ascii=False), {"prompt_tokens": 1, "completion_tokens": 1}

        for p in (mock.patch.object(llm_builtin, "_read_model", read), mock.patch.object(llm_builtin, "_answer", answer_), mock.patch.object(llm_builtin, "problem", lambda path=None: "")):
            p.start()
            case.addCleanup(p.stop)
        case.addCleanup(llm_builtin.unload)


class QueueTest(WorkspaceCase):
    def test_same_name_in_another_folder_invalidates_a_turn_but_an_alias_does_not(self):
        from kakapo.studio.conversation.director import Director

        a, b = model_folder(self.ws, "director", "one"), model_folder(self.ws, "director", "two")
        alias = a.parent / "selected"
        alias.symlink_to(a)
        model = StandIn(self)
        with mock.patch.dict(os.environ, {"KAKAPO_LLM_PATH": str(a)}), mock.patch.object(memory, "make_room") as reserve, \
                mock.patch.object(director_profile, "_digest", side_effect=AssertionError("hashed weights")):
            director = Director()
            key = llm.selection_identity()
            self.assertEqual(director.ask("one", SCHEMA), {"a": "one"})
            os.environ["KAKAPO_LLM_PATH"] = str(alias)
            self.assertEqual(llm.selection_identity(), key)
            self.assertEqual(director.ask("two", SCHEMA), {"a": "two"})
            self.assertTrue(llm.ready())
            self.assertEqual(llm.loaded_path(), alias)
            self.assertEqual(reserve.call_count, 1)
            os.environ["KAKAPO_LLM_PATH"] = str(b)
            self.assertNotEqual(llm.selection_identity(), key)
            with self.assertRaises(ValueError):
                director.ask("stale", SCHEMA)
            self.assertEqual(model.loads, [a])
            self.assertEqual(Director().ask("three", SCHEMA), {"a": "three"})
            self.assertEqual(model.loads, [a, b])
            self.assertEqual(reserve.call_count, 2)

    def test_replacing_weights_or_tokenizer_invalidates_the_loaded_model_and_pinned_request(self):
        folder = model_folder(self.ws, "director")
        model = StandIn(self)
        with mock.patch.dict(os.environ, {"KAKAPO_LLM_PATH": str(folder)}), mock.patch.object(memory, "make_room") as reserve:
            llm.ensure()
            for n, name in enumerate(("model.safetensors", "tokenizer.json", "config.json", "chat_template.jinja"), 1):
                old = llm.selection_identity()
                pending = llm.local_completion(SimpleNamespace(policy="personal"))
                replacement = folder / "replacement"
                replacement.write_text("[]")
                replacement.replace(folder / name)
                self.assertFalse(llm.ready())
                self.assertIsNone(llm.loaded_path())
                self.assertNotEqual(old, llm.selection_identity())
                with self.assertRaises(llm_builtin.Unavailable):
                    pending("stale", SCHEMA, max_tokens=20)
                reserve.assert_not_called()
                self.assertEqual(len(model.loads), n)
                llm.ensure()
                llm.ensure()
                self.assertTrue(llm.ready())
                self.assertEqual(len(model.loads), n + 1)

    def test_a_replacement_during_load_is_not_published_as_ready(self):
        folder = model_folder(self.ws, "director")
        model = StandIn(self)
        read = llm_builtin._read_model

        def swap(path):
            result = read(path)
            (path / "tokenizer.json").write_text("changed during load")
            return result

        with mock.patch.dict(os.environ, {"KAKAPO_LLM_PATH": str(folder)}):
            with mock.patch.object(llm_builtin, "_read_model", swap), self.assertRaises(llm_builtin.Unavailable):
                llm.ensure()
            self.assertFalse(llm_builtin.loaded())
            llm.ensure()
            self.assertTrue(llm.ready())
            self.assertEqual(model.loads, [folder, folder])

    def test_a_named_chat_plugin_does_not_depend_on_the_folder_picker(self):
        from kakapo.services import steps

        with mock.patch.object(steps, "chosen", return_value="example.chat"), \
                mock.patch.object(config, "llm_path", side_effect=AssertionError("read the folder")):
            self.assertEqual(llm.selection_identity(), ("plugin", "example.chat"))

    def test_requests_from_several_threads_are_answered_in_turn_by_one_thread(self):
        folder = model_folder(self.ws, "m")
        model = StandIn(self)
        with mock.patch.dict(os.environ, {"KAKAPO_LLM_PATH": str(folder)}), mock.patch.object(llm, "slots", lambda default=1: 4):
            self.assertFalse(llm.ready())
            got = list(llm.together(lambda k: llm.ask(f"第{k}句", SCHEMA), range(8)))
            self.assertEqual(got, [{"a": f"第{k}句"} for k in range(8)])  # each its own answer, in order
            self.assertEqual((model.most, model.threads, model.loads), (1, {"llm-builtin"}, [folder]))  # one at a time, loaded once
            self.assertTrue(llm.ready() and llm_builtin.loaded())
            llm.unload()
            self.assertFalse(llm.ready() or llm_builtin.loaded())
            self.assertEqual(llm.ask("再问", SCHEMA), {"a": "再问"})  # loaded again on the next request
            self.assertEqual(len(model.loads), 2)

    def test_another_folder_replaces_the_model_loaded(self):
        a, b = model_folder(self.ws, "a"), model_folder(self.ws, "b")
        model = StandIn(self)
        with mock.patch.dict(os.environ, {"KAKAPO_LLM_PATH": str(a)}):
            llm.ensure()
            self.assertTrue(llm.ready())
            os.environ["KAKAPO_LLM_PATH"] = str(b)
            self.assertFalse(llm.ready())  # the one loaded is not the one chosen
            llm.ensure()
            self.assertEqual((llm_builtin.loaded_path(), model.loads), (b, [a, b]))


@unittest.skipUnless(HAVE_WEB, "needs fastapi and httpx")
class StudioTest(WorkspaceCase):
    def setUp(self):
        super().setUp()
        from fastapi.testclient import TestClient

        from kakapo.studio import server

        self.write_json("clone/bank/bank.json", {"NARRATOR": [clip("n1")], "阿明": [clip("m1")]})
        self.folder = model_folder(self.ws, "director-0.8b-ep6")
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("KAKAPO_LLM_PATH", None)  # as installed: the model folder in work/models/chat is the chat model
        os.environ.pop("KAKAPO_REVIEWER_PATH", None)
        os.environ.pop("KAKAPO_ASSISTANT", None)  # as installed: the assistant talks through the chat model
        self.server = server
        self.engine = speech_engine(self, start=True)
        self.addCleanup(self.engine.close)
        self.client = TestClient(server.create_app(self.engine))
        self.addCleanup(self.client.close)

    def test_local_model_test_is_explicit_bounded_and_does_not_assign_or_execute(self):
        path = model_folder(self.ws, "another-model")
        url = "/api/models/test"
        before = config.llm_path()
        with mock.patch.object(llm_builtin, "problem", return_value=""), mock.patch.object(llm_builtin, "complete") as complete:
            self.assertEqual(self.client.post(url, json={"path": "/outside"}).status_code, 400)
            with self.engine.lock:
                self.assertEqual(self.client.post(url, json={"path": str(path)}).status_code, 409)
            complete.assert_not_called()
            complete.return_value = dict(tool_calls=[dict(type="function", function=dict(name="studio_test", arguments={}))])
            self.assertEqual(self.client.post(url, json={"path": str(path)}).json(), {"tools": True})
            complete.assert_called_once()
            options = complete.call_args.kwargs
            self.assertEqual(options["path"], path)
            self.assertEqual(options["expected"], director_profile.identity(path))
            self.assertEqual(options["max_tokens"], 256)
            self.assertEqual([t["function"]["name"] for t in options["tools"]], ["studio_test"])
            complete.return_value = dict(tool_calls=[dict(type="function", function=dict(name="delete", arguments={}))])
            self.assertEqual(self.client.post(url, json={"path": str(path)}).status_code, 422)
            complete.side_effect = [NotImplemented, ("OK", {})]
            self.assertEqual(self.client.post(url, json={"path": str(path)}).json(), {"tools": False})
            self.assertFalse(self.engine.lock.locked())
            self.assertEqual(config.llm_path(), before)

    def test_model_library_counts_local_shards_once_and_keeps_offline_choices_visible(self):
        other = model_folder(self.ws, "tools")
        (other / "part-2.safetensors").write_bytes(b"12345")
        (other / "notes.txt").write_bytes(b"ignored")
        (other / "audio").mkdir()
        (other / "audio/model.safetensors").write_bytes(b"encoder")
        missing = other.parent / "disconnected"
        os.environ["KAKAPO_ASSISTANT"] = str(missing)
        models = self.client.get("/api/models").json()
        options = {o["id"]: o["weight_bytes"] for o in models["llm"]["options"]}
        self.assertEqual(options, {str(self.folder): 2, str(other): 14, str(missing): None})
        self.assertEqual(models["assistant"]["current"], str(missing))

    def test_the_folder_is_listed_chosen_and_remembered(self):
        m = self.client.get("/api/models").json()["llm"]
        self.assertEqual((m["current"], [(o["id"], o["label"], o["loaded"]) for o in m["options"]]), (str(self.folder), [(str(self.folder), "director-0.8b-ep6", False)]))
        newer = model_folder(self.ws, "director-0.8b-ep8")  # a new version arrives beside it
        self.assertEqual(self.client.post("/api/model", json={"llm": f"{self.ws}/nowhere"}).status_code, 400)
        with mock.patch.object(llm_builtin.importlib.util, "find_spec", lambda name: object()):
            m = self.client.post("/api/model", json={"llm": str(newer)}).json()["llm"]
        self.assertEqual((m["current"], config.llm_path(), [o["label"] for o in m["options"]]), (str(newer), newer, ["director-0.8b-ep6", "director-0.8b-ep8"]))
        with open(os.path.join(self.ws, "studio/custom/settings.json")) as f:
            self.assertEqual(json.load(f), {"llm_path": str(newer)})

    def test_the_assistant_can_take_a_folder_of_its_own_and_hand_the_conversation_back(self):
        first = self.client.get("/api/models").json()["assistant"]
        self.assertEqual((first["current"], first["follows"]), (str(self.folder), True))
        self.assertIsNone(llm_providers.chosen())
        general = model_folder(self.ws, "general-9b", "elsewhere")  # kept outside the chat folder, as another app keeps it
        self.assertEqual(self.client.post("/api/model", json={"assistant": f"{self.ws}/nowhere"}).status_code, 400)
        with mock.patch.object(llm_builtin.importlib.util, "find_spec", lambda name: object()):
            m = self.client.post("/api/model", json={"assistant": str(general)}).json()
            # The chat model keeps script, casting and direction.
            self.assertEqual((m["assistant"]["current"], m["assistant"]["follows"], m["llm"]["current"]),
                             (str(general), False, str(self.folder)))
            self.assertEqual((llm_providers.folder(), config.llm_path()), (general, self.folder))
            self.assertEqual([o["kind"] for o in m["assistant"]["options"]], ["folder", "folder"])
            self.assertEqual(llm.assistant_completion(SimpleNamespace(policy="personal")).folder, general.resolve())
            self.assertIsNone(llm.assistant_completion(SimpleNamespace(policy="commercial-safe")))
            setup = self.client.get("/api/setup").json()["llm"]
            self.assertEqual((setup["path"], setup["assistant"]), (str(self.folder), "general-9b"))
            with open(os.path.join(self.ws, "studio/custom/settings.json")) as f:
                self.assertEqual(json.load(f), {"assistant": f"folder:{general}"})
            # Choosing the chat model's own folder returns the conversation to it.
            m = self.client.post("/api/model", json={"assistant": str(self.folder)}).json()["assistant"]
        self.assertEqual((m["current"], m["follows"]), (str(self.folder), True))
        self.assertIsNone(llm_providers.chosen())
        # So does choosing nothing.
        with mock.patch.object(llm_builtin.importlib.util, "find_spec", lambda name: object()):
            self.client.post("/api/model", json={"assistant": str(general)})
            m = self.client.post("/api/model", json={"assistant": ""}).json()["assistant"]
        self.assertEqual((m["follows"], llm_providers.chosen()), (True, None))
        self.assertIsNone(llm.assistant_completion(SimpleNamespace(policy="personal")))

    def test_reviewer_and_agent_pin_their_own_folders_and_follow_only_when_requested(self):
        from kakapo.studio.conversation.director import Director

        other = model_folder(self.ws, "new-director", "separate")
        listener = model_folder(self.ws, "listener", "audio")
        cfg = dict(assistant=f"folder:{self.folder}", reviewer=str(listener), llm=str(other))
        with mock.patch.object(llm_builtin, "problem", return_value=""):
            info = self.client.post("/api/model", json=cfg).json()
            self.assertFalse(info["assistant"]["follows"])
            self.assertFalse(info["reviewer"]["follows"])
            self.assertTrue(all(not x["audio"] for x in info["reviewer"]["options"]))
            for key in ["KAKAPO_REVIEWER_PATH", "KAKAPO_ASSISTANT", "KAKAPO_LLM_PATH"]:
                os.environ.pop(key, None)  # reload from saved preferences
            director = Director()
            self.assertTrue(director.available)
            self.assertEqual(config.reviewer_path(), listener)
            self.assertEqual(director._complete.folder, other)
            self.assertEqual(director._own().folder, self.folder)
            self.client.post("/api/model", json={"llm": str(self.folder)})
            self.assertEqual(config.reviewer_path(), listener)
            self.client.post("/api/model", json={"reviewer": ""})
            self.assertEqual(config.reviewer_path(), self.folder)
            self.client.post("/api/model", json={"llm": str(other)})
            self.assertEqual(config.reviewer_path(), other)
            self.assertEqual(llm_providers.folder(), self.folder)

    def test_bad_reviewer_rejects_the_whole_change(self):
        invalid = str(Path(self.ws) / "missing")
        response = self.client.post("/api/model", json={"assistant": "", "reviewer": invalid})
        self.assertEqual(response.status_code, 400)
        self.assertIsNone(config.reviewer_chosen())
        self.assertEqual(config.llm_path(), self.folder)

    def test_the_two_text_roles_share_one_loaded_model_at_a_time(self):
        general = model_folder(self.ws, "general-9b", "elsewhere")  # kept outside the chat folder, as another app keeps it
        model = StandIn(self)
        os.environ["KAKAPO_ASSISTANT"] = str(general)  # a bare path means a folder
        talk = llm.assistant_completion(SimpleNamespace(policy="personal"))
        self.assertEqual(json.loads(talk("hello", SCHEMA, max_tokens=20)[0]), {"a": "hello"})
        self.assertEqual(llm.ask("再问", SCHEMA), {"a": "再问"})  # a Director step still uses the chat model
        self.assertEqual(model.loads, [general, self.folder])
        # Releasing the assistant's folder unloads it only if neither role uses it.
        self.client.post("/api/model", json={"assistant": str(self.folder)})
        self.assertTrue(llm.ready())

    def test_models_picker_keeps_an_alias_warm_and_detects_a_retargeted_symlink(self):
        other = model_folder(self.ws, "candidate", "elsewhere")
        link = Path(self.ws).resolve() / "chosen"
        link.symlink_to(self.folder)
        model = StandIn(self)
        llm.ensure()
        result = self.client.post("/api/model", json={"llm": str(link)})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(config.llm_path(), link)
        self.assertTrue(llm.ready())
        self.assertEqual(sum(item["loaded"] for item in result.json()["llm"]["options"]), 1)
        llm.ensure()
        self.assertEqual(model.loads, [self.folder])
        link.unlink()
        link.symlink_to(other)
        self.assertFalse(llm.ready())
        options = self.client.get("/api/models").json()["llm"]["options"]
        self.assertFalse(next(o["loaded"] for o in options if o["id"] == str(link)))
        llm.ensure()
        llm.ensure()
        self.assertEqual(model.loads, [self.folder, other])

    def test_the_models_sheet_sets_the_folder_or_says_what_is_wrong(self):
        s = self.client.get("/api/setup").json()["llm"]
        self.assertEqual((s["path"], s["dir"]), (str(self.folder), str(Path(self.ws).resolve() / "work/models/chat")))
        r = self.client.post("/api/setup/llm", json={"path": os.path.join(self.ws, "studio")})
        self.assertEqual(r.status_code, 400)
        self.assertIn("is not a chat model's folder", r.json()["detail"])
        other = model_folder(self.ws, "ep9", "elsewhere")
        with mock.patch.object(llm_builtin.importlib.util, "find_spec", lambda name: object()):
            s = self.client.post("/api/setup/llm", json={"path": str(other)}).json()["llm"]
        self.assertEqual((s["path"], s["problem"] == "" or "packages" in s["problem"]), (str(other), True))

    def test_without_a_model_the_steps_say_what_is_missing(self):
        os.environ["KAKAPO_LLM_PATH"] = os.path.join(self.ws, "nowhere")
        lines = [{"label": "NARRATOR", "voice": "NARRATOR", "text": "一句。"}]
        r = self.client.post("/api/direct", json={"lines": lines, "nums": [1]})
        self.assertEqual(r.status_code, 503)
        self.assertIn("is not a chat model's folder", r.json()["detail"])
        self.assertEqual(self.client.post("/api/parse", json={"text": "他说：“走吧。”"}).json()["method"], "rules")  # split by rules meanwhile

    def test_a_text_is_split_by_the_studios_own_model(self):
        StandIn(self, lambda prompt, schema: {n: {"name": "阿明", "speaker": "C1", "mood": "neutral"} for n in schema["properties"]})
        self.assertFalse(self.client.get("/api/info").json()["llm"])  # nothing loaded yet
        r = self.client.post("/api/parse", json={"text": "夜里很冷。“你怎么才来？”阿明问。"}).json()
        self.assertEqual((r["method"], [l["voice"] for l in r["lines"] if l["label"] == "阿明"]), ("llm", ["阿明"]))
        self.assertTrue(self.client.get("/api/info").json()["llm"])
        self.assertEqual(self.server.memory.loaded().get("llm"), llm_builtin.need_gb(self.folder))  # counted with the other models
        self.client.post("/api/unload", json={})
        self.assertFalse(llm_builtin.loaded())

    def test_cast_automatically_uses_it_too(self):
        self.write_json("clone/bank/voice_cards.json", {"阿明": {"profile": {"gender": "男", "age": "青年", "identity": "学生", "personality": ["急"], "speech": "快"}, "sound": {}}})
        model = StandIn(self, lambda prompt, schema: {"ranking": ["阿明"], "why": "唯一的声音"} if "ranking" in schema["properties"] else
                        {"gender": "男", "age": "中年", "identity": "船工", "personality": ["沉稳"], "speech": "平和", "summary": "老船工"})
        lines = [{"label": "NARRATOR", "voice": "NARRATOR", "text": "老周说："}, {"label": "老周", "voice": "NARRATOR", "text": "走吧。"}]
        r = self.client.post("/api/cast", json={"lines": lines})
        self.assertEqual((r.status_code, r.json()["voices"], model.loads), (200, ["NARRATOR", "阿明"], [self.folder]))


    def chat_rows(self):
        return {x["short"]: x for x in self.client.get("/api/plugins").json()["plugins"] if x["task"] == "llm"}

    @mock.patch.object(llm_builtin.importlib.util, "find_spec", lambda name: object())
    def test_assistant_protects_its_weights_and_undo_restores_follow_mode(self):
        from fastapi import FastAPI

        from kakapo import models as catalog
        from kakapo.studio import models_api, plugins_api
        from kakapo.studio.conversation import library

        get, select = models_api.mount(FastAPI(), self.engine)
        select(folder=str(self.folder))
        other = model_folder(self.ws, "kakapo-director-2b")
        (other / catalog.DONE_MARK).touch()
        studio = SimpleNamespace(models=get, select_model=select)
        info = get()
        entry = next(o for o in info["assistant"]["options"] if o["id"] == str(other))
        self.assertTrue(info["assistant"]["follows"])
        receipt = library.model_change(studio, info, "assistant", entry, lambda en, zh: en)["execute"]()
        self.assertEqual(get()["assistant"]["current"], str(other))
        self.assertTrue(self.chat_rows()["director-2b"]["in_use"])
        with mock.patch.object(plugins_api.su, "remove", return_value=[]) as remove:
            self.assertEqual(self.client.delete("/api/plugins/kakapo.director-2b").status_code, 409)
            remove.assert_not_called()
        select(folder=str(other))
        receipt["undo"]()
        self.assertTrue(get()["assistant"]["follows"])
        self.assertEqual(get()["assistant"]["current"], str(other))

    def test_the_models_sheet_downloads_uses_and_removes_the_studios_chat_models(self):
        from kakapo import models as catalog
        from kakapo.studio import plugins_api

        rows = self.chat_rows()  # each is a bundled plugin
        self.assertEqual((sorted(rows), rows["director-0.8b"]["default"], rows["director-0.8b"]["state"]["installed"]), (["director-0.8b", "director-2b"], True, False))
        self.assertEqual((rows["director-2b"]["id"], rows["director-2b"]["default"]), ("kakapo.director-2b", False))
        with mock.patch.object(plugins_api.Jobs, "start", return_value="j1") as start:  # no download here
            self.assertEqual(self.client.post("/api/plugins/kakapo.director-2b/setup").status_code, 200)
        self.assertEqual(start.call_args[0][0].id, "kakapo.director-2b")
        with open(os.path.join(self.ws, "studio/custom/settings.json")) as f:
            self.assertEqual(json.load(f), {"llm_path": str(self.folder)})  # the model in use is noted, so the download does not take its place
        ready = mock.patch.object(config, "has_packages", return_value=True)  # its environment is there, on every system
        ready.start()
        self.addCleanup(ready.stop)
        large = model_folder(self.ws, "kakapo-director-2b")  # the download, finished
        (large / catalog.DONE_MARK).touch()
        row = self.chat_rows()["director-2b"]
        self.assertEqual((row["state"]["installed"], row["chat"]["in_use"], row["chat"]["folder"]), (True, False, str(large)))
        self.assertEqual(config.llm_path(), self.folder)
        with mock.patch.object(llm_builtin.importlib.util, "find_spec", lambda name: object()):
            self.assertEqual(self.client.post("/api/setup/llm", json={"path": row["chat"]["folder"]}).status_code, 200)  # Use
        self.assertEqual(({k: x["chat"]["in_use"] for k, x in self.chat_rows().items()}, config.llm_path()), ({"director-0.8b": False, "director-2b": True}, large))
        r = self.client.delete("/api/plugins/kakapo.director-2b")
        self.assertEqual(r.status_code, 409)
        self.assertIn("chat model in use", r.json()["detail"])
        with mock.patch.object(llm_builtin.importlib.util, "find_spec", lambda name: object()):
            self.client.post("/api/setup/llm", json={"path": str(self.folder)})
        r = self.client.delete("/api/plugins/kakapo.director-2b")
        self.assertEqual((r.status_code, r.json()["deleted"], r.json()["kept"]), (200, [str(large)], "listed"))
        self.assertFalse(large.exists())


@unittest.skipUnless(os.environ.get("KAKAPO_TEST_LLM"), "set KAKAPO_TEST_LLM to a chat model's folder (and _REQUESTS, _ANSWERS) to load it")
class RealModelTest(unittest.TestCase):
    """Loads the model (about 1.5 GB for the studio's 0.8B) and answers a few held-out requests of two steps."""

    PER_JOB = 3

    def test_a_split_and_a_direction_match_the_reference_answers(self):
        refs, picked = {}, {"split": [], "words": []}
        with open(os.environ["KAKAPO_TEST_LLM_ANSWERS"]) as f:
            for line in f:
                r = json.loads(line)
                refs[r["key"]] = json.loads(r["answer"]) if isinstance(r["answer"], str) else r["answer"]
        with open(os.environ["KAKAPO_TEST_LLM_REQUESTS"]) as f:
            for line in f:
                r = json.loads(line)
                if r["job"] in picked and r["key"] in refs and len(picked[r["job"]]) < self.PER_JOB:
                    picked[r["job"]].append(r)
        self.assertTrue(all(picked.values()), "no split or words request with a reference answer")

        def labels(v, schema, path=""):  # the answer's choices and numbers (free text differs between runtimes at near ties)
            if "enum" in schema or schema.get("type") in ("integer", "number", "boolean"):
                yield path, v
            elif schema.get("type") == "object":
                for k, sub in schema.get("properties", {}).items():
                    if isinstance(v, dict) and k in v:
                        yield from labels(v[k], sub, f"{path}/{k}")

        env = {"KAKAPO_LLM_PATH": os.environ["KAKAPO_TEST_LLM"]}
        with mock.patch.dict(os.environ, env):
            self.addCleanup(llm.unload)
            for job, requests in picked.items():
                same = total = 0
                for r in requests:
                    got, problems = llm.ask(r["prompt"], r["schema"], max_tokens=r["max_tokens"], retries=0), []
                    self.assertEqual(llm.conform(got, r["schema"], problems=problems), got)  # the schema was kept
                    self.assertEqual(problems, [])
                    mine = dict(labels(got, r["schema"]))
                    for path, v in labels(refs[r["key"]], r["schema"]):
                        total += 1
                        same += mine.get(path) == v
                self.assertGreaterEqual(same / total, 0.9, f"{job}: {same} of {total} choices as in the reference answers")
            self.assertTrue(llm.ready())
            llm.unload()
            self.assertFalse(llm_builtin.loaded())


if __name__ == "__main__":
    unittest.main()
