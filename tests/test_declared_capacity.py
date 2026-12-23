"""Limits that follow what a model or plugin declares instead of a fixed number."""
from kakapo.services import speak
from kakapo.studio.conversation import discovery, memory


def _functions(n):
    return {f"studio_op{i}": {"name": f"studio_op{i}", "description": "x" * 200,
                              "parameters": {"type": "object", "properties": {}}} for i in range(n)}


def test_a_menu_that_fits_the_declared_window_skips_discovery(monkeypatch):
    functions = _functions(40)
    monkeypatch.setattr(memory, "context_tokens", lambda: None)
    assert not discovery.fits(functions), "no declared window: keep searching"
    monkeypatch.setattr(memory, "context_tokens", lambda: 8_000)
    assert not discovery.fits(functions), "a small window still defers"
    monkeypatch.setattr(memory, "context_tokens", lambda: 200_000)
    assert discovery.fits(functions), "a large window shows every schema"


def test_a_declared_speed_range_is_read_from_the_manifest_control():
    assert speak._range({"type": "number", "minimum": 0.5, "maximum": 2.0}) == [0.5, 2.0]
    assert speak._range({"default": 1.0, "about": "0.25 to 4.0"}) is None
    assert speak._range(None) is None
