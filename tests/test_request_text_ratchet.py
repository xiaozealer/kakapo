"""No gate reads the request text: the model reads it, Studio checks the typed arguments.

The user's words may reach a model, a log, or the conversation history shown in
the panel. Nothing else in Studio may read them. ALLOWED lists each remaining read with its reason; the test fails when a
function gains a read, a new function starts reading, or a listed read is gone
(then delete its entry).
"""
import ast
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STUDIO = ROOT / "src/kakapo/studio"
SOURCES = [*sorted((STUDIO / "conversation").rglob("*.py")),
           *(STUDIO / name for name in (
               "book_scope.py", "assistant_books.py", "assistant_book_sound.py", "assistant_book_effect.py",
               "assistant_book_performance.py", "assistant_book_edit.py", "assistant_book_listen.py", "sound_request.py",
               "language_request.py", "recipe_steps.py"))]
# Attributes that hold the user's words on the objects the editor passes around.
TEXT = {"message", "plan_request", "text", "action", "protect"}
HOLDERS = {"chat", "fresh", "inspection", "req", "request", "command", "self"}
# Functions whose purpose is to interpret the request text. Removed ones stay listed so they cannot return.
PARSERS = {
    "selection": {"split", "clip_references", "named", "roles", "ordinals", "check_clip", "points_here"},
    "quantities": {"literals", "specified", "hints", "unaccounted"},
    "sound_request": {"excluded", "background", "quoted_delivery", "scope", "clock", "description_kind", "scripted"},
    "assistant": {"find_times", "find_quoted", "match_intent", "split_parts", "propose", "by_rules"},
    "library": {"model_target", "custom_audition"},
    "mix": {"is_adjustment", "level_followup"},
    "review": {"wants_cuts", "target", "whole_mix"},
    "language_request": {"destination", "exclusion"},
    "speech": {"single", "controls"},
    "score_request": {"split"},
    "timeline_request": {"parse"},
}
# Each remaining read and why it is not a gate.
ALLOWED = {
    "conversation/__init__.py::Conversation.present": (1, "logs the prompt with the turn"),
    "conversation/dialogue.py::Dialogue.frame": (1, "the model's input"),
    "conversation/dialogue.py::Dialogue.present": (1, "the history entry shown in the panel and sent back to the model"),
    "conversation/series.py::_continuation": (3, "carries the request into the next step's model frame"),
    "conversation/series.py::_revision": (1, "keeps the request for the revised plan's model frame"),
    "conversation/staged.py::_fill": (1, "the staged model adapter shows the model the measurements written in the request"),
    "conversation/workflows.py::_score": (1, "the musical brief for the Director model (reading.music_direction)"),
}
# The deleted keyword route's modules. They must not return.
RULES_ENGINE = {"kakapo.studio.assistant", "kakapo.studio.timeline_request", "kakapo.studio.speaker_levels"}


def reads():
    counts = Counter()
    for path in SOURCES:
        if not path.exists():
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        rel = path.relative_to(STUDIO).as_posix()
        stack = []

        def visit(node):
            named = isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            if named:
                stack.append(node.name)
            where = f"{rel}::{'.'.join(stack) or '<module>'}"
            if (isinstance(node, ast.Attribute) and node.attr in TEXT and isinstance(node.value, ast.Name)
                    and node.value.id in HOLDERS and isinstance(node.ctx, ast.Load)):
                counts[where] += 1
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name)
                    and node.func.attr in PARSERS.get(node.func.value.id, ())):
                counts[where] += 1
            for child in ast.iter_child_nodes(node):
                visit(child)
            if named:
                stack.pop()

        visit(tree)
    return counts


def _imports(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    package = "kakapo.studio." + ".".join(path.relative_to(STUDIO).with_suffix("").parts[:-1])
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parent = package.rsplit(".", node.level - 1)[0] if node.level > 1 else package
                base = f"{parent}.{base}".rstrip(".")
            yield base
            yield from (f"{base}.{alias.name}" for alias in node.names)


def test_only_listed_reads_of_the_request_remain():
    current = reads()
    expected = {where: count for where, (count, _) in ALLOWED.items()}
    assert dict(current) == expected, (
        "Studio must not read the request text; the model reads it. Gate on typed arguments instead. "
        f"Unlisted or changed: { {k: v for k, v in current.items() if expected.get(k) != v} }, "
        f"listed but gone: {sorted(set(expected) - set(current))}")


def test_the_keyword_route_stays_deleted():
    for module in RULES_ENGINE:
        assert not (ROOT / "src" / (module.replace(".", "/") + ".py")).exists(), module
    assert not (STUDIO / "assistant_api.py").exists()
    for path in sorted(STUDIO.rglob("*.py")):
        found = set(_imports(path)) & RULES_ENGINE
        assert not found, f"{path.relative_to(STUDIO)} imports {found}"
