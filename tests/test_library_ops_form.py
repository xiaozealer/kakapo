"""Only a directly completed editor form can supply names absent from the message."""
from types import SimpleNamespace

import pytest

from kakapo.project.model import ProjectError
from kakapo.studio.conversation import library_ops
from kakapo.studio.conversation.planning import Planner
from tests.test_assistant_books import studio as studio
from tests.test_conversation import desk as desk
from tests.test_library_ops import bank as bank


@pytest.mark.parametrize("step", [
    dict(op="new_project", name="Freight"),
    dict(op="duplicate_project", name="Other cut"),
    dict(op="set_narrator", voice="Sam"),
    dict(op="voice_preset", preset="North", voice="Maya"),
    dict(op="new_bank", name="Test Bank"),
])
def test_typed_names_are_the_authority_for_model_and_form_calls(step, desk, bank):
    # The request wording no longer has to repeat a typed name; both callers get the same approval card.
    project = desk.p if "project" in step["op"] else None
    chat = SimpleNamespace(studio=desk.service, ctx={"workspace": "timeline" if project else "voices"}, project=project,
                           t=lambda en, zh: en, message=step["op"].replace("_", " "))
    planner = Planner(library_ops.catalog(chat))
    plan = planner.validate(dict(steps=[step]))
    assert planner.prepare(chat, plan)["confirm"]
    chat.form = True
    draft = planner.prepare(chat, plan)
    assert draft["confirm"]
    assert draft["execute"]()["refresh"] == ("project" if project else "voices")


def test_form_cannot_override_selection_or_invent_preset(desk, bank):
    chat = SimpleNamespace(studio=desk.service, ctx=dict(workspace="voices", voice="Sam"), project=None,
                           t=lambda en, zh: en, message="set narrator", form=True)
    planner = Planner(library_ops.catalog(chat))
    for step in [dict(op="set_narrator", voice="Maya"), dict(op="voice_preset", preset="Invalid")]:
        with pytest.raises(ProjectError):
            planner.prepare(chat, planner.validate(dict(steps=[step])))
