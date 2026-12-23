"""A preview's revision survives a browser JSON round trip and changes with the view or the edit."""
from kakapo.studio.timeline_plan import revision


def test_revision_ignores_the_float_forms_json_stringify_drops():
    view = {"clips": {"c1": {"start_s": 5}}}
    assert revision(view, {"clip": "c1", "set": {"gain_db": -3.0}}) == revision(view, {"clip": "c1", "set": {"gain_db": -3}})


def test_revision_changes_with_the_view_and_the_edit():
    view = {"clips": {"c1": {"start_s": 5}}}
    edit = {"clip": "c1", "set": {"gain_db": -3}}
    assert revision(view, edit) != revision({"clips": {"c1": {"start_s": 6}}}, edit)
    assert revision(view, edit) != revision(view, {"clip": "c1", "set": {"gain_db": -2.5}})
    assert revision(view) == revision(view, None)
