"""The same typed call gets the same outcome, whatever the user wrote.

The model reads the request; Studio checks only the typed arguments, the scope,
locks, licences, stale state and limits. For every operation the model is
offered in several editor contexts, this sends one scripted call with arguments
built from the operation's own schema, under different messages, and compares
what comes back: the status, the card and its subjects, the observation the
model sees, and, for a card that applies at once, the receipt and its undo.
"""
import json
import time

import pytest

from kakapo.studio.conversation import preview
from kakapo.tts import banks
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_conversation import act
from tests.test_conversation import desk as desk
from tests.test_library_ops import bank as bank
from tests.test_voice_control_ops import chapter as chapter

# A paraphrase built from the operation's purpose, another language, a message naming
# nothing, a near-empty one, and one that names other items and asks to leave them alone.
OTHER = "Leave Maya, Sam, the music, chapter 2 and clip c2 alone. Don't change anything, do not add Guest."
MESSAGES = ("{purpose}", "请帮我处理一下这个。", "Do what you think is best.", "…", OTHER)
# The parts of a card that say what would happen. Tokens and turn ids are fresh on every call.
CARD = ("action", "title", "scope", "detail", "details", "warning", "command", "commandArgs", "audio", "links",
        "status", "tool_error", "question")
# Frame fields the model sees after a call, apart from the user's own words.
SEEN = ("reference", "rejected", "observations", "selection", "workflows")


def _value(schema):
    """A schema-valid value: the default, the first choice, the smallest number, a short placeholder."""
    if "default" in schema:
        return schema["default"]
    for key in ("anyOf", "oneOf"):
        if key in schema:
            return _value(next((s for s in schema[key] if s.get("type") != "null"), schema[key][0]))
    if "enum" in schema:
        return schema["enum"][0]
    if "const" in schema:
        return schema["const"]
    kind = schema.get("type")
    if kind == "boolean":
        return False
    if kind in ("integer", "number"):
        low = schema.get("minimum", schema.get("exclusiveMinimum", 0) + (1 if kind == "integer" else .5))
        high = schema.get("maximum", schema.get("exclusiveMaximum", low + 2))
        value = min(max(low, 1), high)
        return int(value) if kind == "integer" else float(value)
    if kind == "array":
        return [_value(schema.get("items", {"type": "string"})) for _ in range(schema.get("minItems", 1))]
    if kind == "object":
        props = schema.get("properties", {})
        return {k: _value(props[k]) for k in schema.get("required", ())}
    return "x" * max(1, schema.get("minLength", 1))


def _call(op, entry):
    arguments = entry.get("arguments", {})
    return dict(op=op, **{k: _value(arguments[k]) for k in entry.get("required", ()) if k in arguments})


def _fresh(value):
    # Audio links carry a one-use id. Compare what they point at, not the id.
    if isinstance(value, dict):
        return {k: "<link>" if k == "url" else _fresh(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_fresh(v) for v in value]
    return value


def _card(response):
    body = response.json()
    if not isinstance(body, dict):
        return response.status_code, body
    return response.status_code, _fresh({k: body[k] for k in CARD if k in body}), "token" in body, bool(body.get("render"))


def _seen(log, start):
    # Everything the model saw after the scripted call, without the words it was given.
    return [{k: frame.get(k) for k in SEEN} for frame, _ in log[start + 1:]]


def _run(post, state, model, op, entry, message):
    queue, log = model
    queue.clear()
    queue.extend([plan(_call(op, entry)), KEEP, KEEP])
    start = len(log)
    before = state()
    try:
        response = post(message)
    except Exception as error:  # A failure is an outcome too, and must not depend on the words either.
        assert state() == before
        return dict(error=type(error).__name__, seen=_seen(log, start)), None
    assert state() == before, (op, message, "asking changed the saved state")
    body = response.json() if response.is_success else None
    applies = isinstance(body, dict) and body.get("token") and not body.get("render") and not body.get("audio")
    return dict(card=_card(response), seen=_seen(log, start)), body if applies else None


def _approve(desk, card, state):
    """Approve a card that applies at once, then undo it: (what the receipt says, whether undo restored everything)."""
    before = state()
    r = desk.client.post("/api/assistant/confirm", json=dict(token=card["token"]))
    start, started = time.monotonic(), r.is_success and bool(r.json().get("job"))
    while r.is_success and r.json().get("job"):
        # A job's result is a new preview. Wait for it, so the next run does not find the worker busy.
        assert time.monotonic() - start < 30
        time.sleep(.02)
        r = desk.client.get("/api/assistant/jobs/" + r.json()["job"])
    if not r.is_success:
        # A worker that stops can leave partial results behind; later runs are not comparable.
        return (r.status_code, None), False
    receipt = r.json()
    if started or receipt.get("token"):
        # A job or a rendered draft leaves results in the local cache, which a second run may reuse,
        # and a draft is a new preview rather than a change. Only the first run is applied.
        return (r.status_code, receipt.get("action")), False
    summary = r.status_code, {k: receipt[k] for k in ("action", "title", "detail", "details") if k in receipt}
    if not receipt.get("undo"):
        return summary, False  # A change without undo stays, and a second run would see it.
    act(desk, receipt, undo=True)
    return summary, state() == before


def _same(op, outcomes):
    first = json.dumps(outcomes[0], sort_keys=True, default=str)
    for message, outcome in zip(MESSAGES[1:], outcomes[1:], strict=True):
        assert json.dumps(outcome, sort_keys=True, default=str) == first, (op, message, outcome, outcomes[0])


def _check(post, state, model, menu_message="Hello"):
    queue, log = model
    queue.clear()
    queue.append(KEEP)
    start = len(log)
    post(menu_message)
    # Every operation the model is shown, and every other one the registry binds here (deferred ones included).
    operations = dict(log[start][0]["tools"]["plan"]["operations"])
    catalog = post.desk.client.post("/api/actions/list", json=dict(context=post.context))
    assert catalog.is_success, catalog.text
    for item in catalog.json()["actions"]:
        parameters = item["parameters"]
        operations.setdefault(item["id"], dict(purpose=item["description"], arguments=parameters.get("properties", {}),
                                               required=parameters.get("required", [])))
    assert operations
    for op, entry in sorted(operations.items()):
        purpose = entry.get("purpose") or op
        runs = [_run(post, state, model, op, entry, message.format(purpose=purpose)) for message in MESSAGES]
        _same(op, [outcome for outcome, _ in runs])
        cards = [card for _, card in runs]
        if not cards[0]:
            continue
        # The effect: every message's card applies the same change. A change that undo cannot fully
        # take back would be seen by the next approval, so only the first such card is applied.
        receipts = []
        for card in cards:
            receipt, restored = _approve(post.desk, card, state)
            receipts.append(receipt)
            if not restored:
                break
        if len(receipts) == len(cards):
            _same(op, receipts)
    return len(operations)
class Poster:
    def __init__(self, desk, context):
        self.desk, self.context = desk, context

    def __call__(self, message):
        return self.desk.client.post("/api/assistant", json=dict(context=self.context, message=message))


def _timeline(desk):
    def state():
        return preview.fingerprint(desk.store.load(desk.p.id)), sorted(p.id for p in desk.store.list())

    return state


@pytest.mark.parametrize("clip", ["c1", None])
def test_timeline_calls_ignore_the_wording(desk, model, clip):
    context = {"workspace": "timeline", "project": desk.p.id, **({"clip": clip} if clip else {})}
    assert _check(Poster(desk, context), _timeline(desk), model) > 5


def test_book_calls_ignore_the_wording(desk, model, studio, chapter):
    shelf = studio.workflow.shelf

    def state():
        chapters = shelf.chapters.find(studio.context["book"], studio.context["chapter"])
        return (preview.fingerprint(chapters) if chapters else None, sorted(p.id for p in desk.store.list()),
                json.dumps([shelf.get(bid) for bid in sorted(shelf.ids())], sort_keys=True, default=str))

    assert _check(Poster(desk, chapter), state, model) > 5


def test_voice_library_calls_ignore_the_wording(desk, model, bank):
    def state():
        return json.dumps([banks.names(bank.root), bank.bank_name, sorted(bank.bank), bank.meta, bank.narrator()],
                          sort_keys=True, default=str)

    assert _check(Poster(desk, dict(workspace="voices", voice="Sam")), state, model) > 3
