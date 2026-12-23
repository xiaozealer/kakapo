"""The prefilled system turn kept across loads (saved_prefixes) and stopping during prefill. Real MLX caches of a tiny
random model, so the state written and read back is what a real model would keep."""
import json
import sys
import threading
from types import SimpleNamespace

import pytest

mx = pytest.importorskip("mlx.core")
pytest.importorskip("mlx_lm")

from mlx_lm.models import llama  # noqa: E402
from mlx_lm.models.cache import RotatingKVCache, make_prompt_cache  # noqa: E402

from kakapo import cancellation, llm_functions, saved_prefixes  # noqa: E402
from kakapo.runtime import chat_client  # noqa: E402

SYSTEM = [(i * 7) % 90 + 1 for i in range(600)]  # instructions and function definitions: more than MIN_TOKENS


class Model(llama.Model):
    pass


@pytest.fixture
def model():
    mx.random.seed(0)
    args = llama.ModelArgs(model_type="llama", hidden_size=32, num_hidden_layers=2, intermediate_size=64,
                           num_attention_heads=4, rms_norm_eps=1e-5, vocab_size=97, num_key_value_heads=2)
    m = Model(args)
    mx.eval(m.parameters())
    return m


def prefill(model, tokens, cache=None):
    cache = make_prompt_cache(model) if cache is None else cache
    logits = model(mx.array([tokens]), cache=cache)[0, -1]
    mx.eval(logits)
    return cache, logits


def test_a_new_load_restores_the_saved_system_turn_and_answers_as_from_scratch(tmp_path, model):
    prompt = SYSTEM + [91, 92, 93]
    live, _ = prefill(model, prompt)
    saved_prefixes.Shelf(tmp_path, "m").keep(live, prompt, len(SYSTEM))
    assert live[0].size() == len(prompt)  # the cache in use is not changed by saving its prefix
    # mlx-lm keeps a buffer longer than the prompt: nothing after the system turn may reach the file.
    assert live[0].keys.shape[2] > len(SYSTEM)
    written = mx.load(str(next((tmp_path / "m").glob("*.safetensors"))))
    assert written and all(a.shape[2] == len(SYSTEM) for a in written.values())
    request = SYSTEM + [94, 95]
    saved, restored = saved_prefixes.Shelf(tmp_path, "m").restore(model, request)  # read again, as after a load
    assert saved == SYSTEM and all(layer.size() == len(SYSTEM) for layer in restored)
    _, warm = prefill(model, request[len(SYSTEM):], restored)
    _, cold = prefill(model, request)
    assert mx.allclose(warm, cold, atol=1e-4).item()
    assert mx.argmax(warm).item() == mx.argmax(cold).item()


def test_only_the_system_turn_is_measured_never_the_users_words():
    """The saved part ends where the first user message's own text begins."""
    def render(messages, tools=None, add_generation_prompt=False, **_):
        text = "".join(f"<{m['role']}>{m['content']}" + (json.dumps(tools) if m["role"] == "system" else "") + "</>"
                       for m in messages)
        return [ord(c) for c in text + ("<assistant>" if add_generation_prompt else "")]

    tokenizer = SimpleNamespace(apply_chat_template=render)
    tools = [dict(type="function", function=dict(name="studio_timeline_clip"))]
    messages = [dict(role="system", content="Rules."), dict(role="user", content="Project Moonlight, chapter 3")]
    tokens = render(messages, tools, add_generation_prompt=True)
    head = llm_functions._system_turn(tokenizer, messages, tools, {}, tokens)
    kept = "".join(chr(t) for t in tokens[:head])
    assert kept.endswith("</><user>") and "studio_timeline_clip" in kept and "Moonlight" not in kept
    assert llm_functions._system_turn(tokenizer, messages[1:], tools, {}, tokens) == 0


def test_requests_with_different_functions_keep_only_what_they_share(tmp_path, model):
    shelf = saved_prefixes.Shelf(tmp_path, "m")
    first = SYSTEM + [10] * 100
    shelf.keep(prefill(model, first)[0], first, len(first))
    assert list(shelf.entries.values()) == [first]
    second = SYSTEM + [11] * 100  # another request's matched functions
    shelf.keep(prefill(model, second)[0], second, len(second))
    assert list(shelf.entries.values()) == [SYSTEM]
    files = sorted(p.name for p in (tmp_path / "m").iterdir())
    third = SYSTEM + [12] * 50  # served: nothing is written
    shelf.keep(prefill(model, third)[0], third, len(third))
    assert sorted(p.name for p in (tmp_path / "m").iterdir()) == files
    # Another workspace's system turn has little in common: it is kept beside it, up to ENTRIES.
    for start in (40, 50):
        other = [start] * 600
        shelf.keep(prefill(model, other)[0], other, len(other))
    assert len(shelf.entries) == saved_prefixes.ENTRIES and SYSTEM not in shelf.entries.values()
    assert len(list((tmp_path / "m").glob("*.safetensors"))) == saved_prefixes.ENTRIES


def test_a_system_turn_that_grows_within_a_conversation_is_not_saved_again(tmp_path, model):
    """A later step offers more functions inside the system turn. The saved one still serves most of it."""
    shelf = saved_prefixes.Shelf(tmp_path, "m")
    first = SYSTEM + [10] * 20 + [3, 4]  # ... the last function, then the end of the system turn
    shelf.keep(prefill(model, first)[0], first, len(first))
    files = {p.name: p.stat().st_mtime_ns for p in (tmp_path / "m").iterdir()}
    grown = SYSTEM + [10] * 20 + [11] * 30 + [3, 4]
    assert shelf.serves(grown)
    shelf.keep(prefill(model, grown)[0], grown, len(grown))
    assert {p.name: p.stat().st_mtime_ns for p in (tmp_path / "m").iterdir()} == files
    _, restored = shelf.restore(model, grown)  # and it still restores the shared part
    assert all(layer.size() == len(first) for layer in restored)


def test_a_changed_layout_or_damaged_entry_is_recomputed(tmp_path, model):
    prompt = SYSTEM + [91]
    saved_prefixes.Shelf(tmp_path, "m").keep(prefill(model, prompt)[0], prompt, len(SYSTEM))
    shelf = saved_prefixes.Shelf(tmp_path, "m")
    other = Model(model.args)
    other.make_cache = lambda: [RotatingKVCache(max_size=64) for _ in other.layers]
    assert shelf.restore(other, prompt) is None and not shelf.entries  # removed, not retried
    assert not list((tmp_path / "m").iterdir())
    saved_prefixes.Shelf(tmp_path, "m").keep(prefill(model, prompt)[0], prompt, len(SYSTEM))
    for f in (tmp_path / "m").glob("*.safetensors"):
        f.write_bytes(b"damaged")
    assert saved_prefixes.Shelf(tmp_path, "m").restore(model, prompt) is None
    assert saved_prefixes.Shelf(tmp_path, "other").restore(model, prompt) is None  # another model sees nothing


def test_a_cache_that_cannot_be_trimmed_is_not_saved(tmp_path, model):
    rotating = Model(model.args)
    rotating.update(model.parameters())
    rotating.make_cache = lambda: [RotatingKVCache(max_size=64) for _ in rotating.layers]
    prompt = SYSTEM + [91]
    saved_prefixes.Shelf(tmp_path, "m").keep(prefill(rotating, prompt)[0], prompt, len(SYSTEM))
    assert not (tmp_path / "m").exists() or not list((tmp_path / "m").iterdir())


def test_saved_prefixes_stay_within_their_byte_budget(tmp_path, model, monkeypatch):
    prompt = SYSTEM + [91]
    old, new = "a" * 24, "b" * 24
    saved_prefixes.Shelf(tmp_path, old).keep(prefill(model, prompt)[0], prompt, len(SYSTEM))
    size = next((tmp_path / old).glob("*.safetensors")).stat().st_size
    monkeypatch.setattr(saved_prefixes, "BYTES", size + size // 2)
    saved_prefixes.Shelf(tmp_path, new).keep(prefill(model, prompt)[0], prompt, len(SYSTEM))
    assert not (tmp_path / old).exists() and len(list((tmp_path / new).glob("*.safetensors"))) == 1
    monkeypatch.setattr(saved_prefixes, "BYTES", size // 2)  # an entry larger than the budget is never written
    saved_prefixes.Shelf(tmp_path, "big").keep(prefill(model, prompt)[0], prompt, len(SYSTEM))
    assert not (tmp_path / "big").exists()


def test_eviction_leaves_unrelated_files_and_other_writers_alone(tmp_path, monkeypatch):
    root = tmp_path / "cache"
    space = root / ("a" * 24)
    space.mkdir(parents=True)
    (space / "notes.txt").write_text("keep")
    (space / ".writing.json").write_text("{")
    (space / "other.safetensors").write_bytes(b"unrelated")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    external = elsewhere / ("c" * 20 + ".safetensors")
    external.write_bytes(b"external")
    (root / ("b" * 24)).symlink_to(elsewhere, target_is_directory=True)
    saved_prefixes.Shelf(root, space.name)
    monkeypatch.setattr(saved_prefixes, "BYTES", 0)
    saved_prefixes._limit(root, keep=root / "new")
    assert external.read_bytes() == b"external"
    assert {p.name for p in space.iterdir()} == {"notes.txt", ".writing.json", "other.safetensors"}


@pytest.mark.parametrize("damage", ["tokens", "state"])
def test_silent_corruption_is_a_cache_miss(tmp_path, model, damage):
    saved_prefixes.Shelf(tmp_path, "m").keep(prefill(model, SYSTEM)[0], SYSTEM, len(SYSTEM))
    index = next((tmp_path / "m").glob("*.json"))
    if damage == "tokens":
        record = json.loads(index.read_text())
        record["tokens"][-1] += 1  # still shares a long prefix and has the right length
        index.write_text(json.dumps(record))
    else:
        state = index.with_suffix(".safetensors")
        data = bytearray(state.read_bytes())
        data[-1] ^= 1  # the tensor header and all dimensions remain valid
        state.write_bytes(data)
    assert saved_prefixes.Shelf(tmp_path, "m").restore(model, SYSTEM) is None
    assert not index.exists()


def test_the_namespace_follows_the_weights_and_runtime(tmp_path, monkeypatch):
    for name, body in (("config.json", "{}"), ("tokenizer.json", "{}"), ("model.safetensors", "a")):
        (tmp_path / name).write_text(body)
    space = saved_prefixes.namespace(tmp_path, "mlx-vlm")
    assert space == saved_prefixes.namespace(tmp_path, "mlx-vlm") != saved_prefixes.namespace(tmp_path, "mlx-lm")
    (tmp_path / "model.safetensors").write_text("ab")
    assert saved_prefixes.namespace(tmp_path, "mlx-vlm") != space
    holder = SimpleNamespace()
    model = Model(llama.ModelArgs(model_type="llama", hidden_size=8, num_hidden_layers=1, intermediate_size=8,
                                  num_attention_heads=1, rms_norm_eps=1e-5, vocab_size=8))
    assert saved_prefixes.attach(model, tmp_path, "mlx-vlm", where=tmp_path / "saved") is not None
    assert llm_functions._shelf(model) is not None and llm_functions._shelf(holder) is None
    monkeypatch.setenv("KAKAPO_SAVED_PREFIXES", "0")
    assert saved_prefixes.attach(model, tmp_path, "mlx-vlm", where=tmp_path / "saved") is None
    assert llm_functions._shelf(model) is None


def test_restoring_and_saving_never_fail_a_request():
    class Store(list):
        def insert_cache(self, _, tokens, cache):
            self.append((tokens, cache))

    store = Store()
    broken = SimpleNamespace(restore=lambda *a: 1 / 0, serves=lambda t: 1 / 0)
    llm_functions._restore(broken, None, store, [1])
    llm_functions._save(broken, None, [], [], {}, [1], None)
    assert store == []
    shelf = SimpleNamespace(restore=lambda model, tokens: ([1, 2], "cache"))
    llm_functions._restore(shelf, None, store, [1, 2, 3])
    llm_functions._restore(shelf, None, store, [1, 2, 3])  # only an empty cache is seeded
    assert store == [([1, 2], "cache")]
    llm_functions._restore(shelf, None, [], [1, 2])  # a store without insert_cache must also fall back
    llm_functions.keep_prefixes(object(), shelf)  # a model without weak reference support


def test_a_stop_during_prefill_ends_the_request_before_its_first_token(monkeypatch):
    stop = threading.Event()
    seen = []

    def generate_step(prompt, model, *, prompt_progress_callback=None):
        yield

    def stream(model, tokenizer, prompt, **options):
        options["prompt_progress_callback"](2048, 10000)
        seen.append("first chunk")
        stop.set()  # the user stops while the prompt is still being read
        options["prompt_progress_callback"](4096, 10000)
        seen.append("second chunk")
        yield SimpleNamespace(text="late", token=1, finish_reason="stop")

    machine = SimpleNamespace()
    module = SimpleNamespace(stream_generate=stream, generate_step=generate_step,
                             TextStateMachine=SimpleNamespace(from_tokenizer=lambda t: machine))
    monkeypatch.setitem(sys.modules, "mlx_lm.generate", module)
    tokenizer = SimpleNamespace(tool_parser=lambda *a: None, has_thinking=False, response_initial_state=None,
                                apply_chat_template=lambda *a, **kw: "prompt")
    with pytest.raises(cancellation.Stopped), cancellation.using(stop):
        llm_functions.chat(None, tokenizer, [], [], 16, float("inf"))
    assert seen == ["first chunk"]
    module.generate_step = lambda prompt, model: None  # an older mlx-lm without the hook still answers
    assert llm_functions._prefill_checks(float("inf")) == {}


def test_the_worker_is_told_where_to_keep_saved_prefixes(tmp_path, monkeypatch):
    seen = {}

    class Client:
        def __init__(self, command, **kwargs):
            seen.update(kwargs)
            self.settings = {"runtime": "mlx-vlm"}

        def start(self):
            pass

    monkeypatch.setenv("KAKAPO_WORKSPACE", str(tmp_path))
    monkeypatch.setattr(chat_client, "WorkerClient", Client)
    chat_client.start("mlx-vlm", tmp_path / "model", python=sys.executable)
    assert seen["load_params"]["cache"] == str(tmp_path.joinpath(*saved_prefixes.FOLDER))
