"""A private layer is replayed only against the saved mix it was previewed on. No model or external service."""
import pytest


def test_revision_checks_the_saved_mix_before_replaying_a_private_layer(tmp_path):
    from types import SimpleNamespace

    import numpy as np
    import soundfile as sf

    from kakapo.project.model import ProjectError
    from kakapo.project.store import ProjectStore
    from kakapo.studio.conversation import tasks
    from kakapo.studio.conversation.preview import Edit

    store = ProjectStore(tmp_path)
    project = store.create("Recording", sample_rate=16000)
    _, track = store.add_track(project.id, "Ambience", kind="effects")
    source = tmp_path / "low.wav"
    sf.write(source, np.full(16000, 0.01), 16000)
    original, clip = store.add_clip(project.id, track.id, [store.artifacts.put(source)])
    studio = SimpleNamespace(workflow=SimpleNamespace(plans=SimpleNamespace(store=store)), listen=lambda name, data: {})
    draft = Edit(studio, original, lambda en, zh: en)
    draft.after.clip(clip.id).gain_db = -3
    preview = tasks._listen(draft, clip.id, True, draft.t, [], intent="add-effect")
    revise = preview["state"]["revise"]
    assert "-6 dB" in revise(delta_db=-3)["title"]
    store.change_clip(project.id, clip.id, gain_db=-7)
    with pytest.raises(ProjectError, match="timeline changed"):
        revise(delta_db=-3)
