"""Local model branding never changes persisted model references or capabilities."""
from pathlib import Path

import pytest

from kakapo import config, llm_providers
from kakapo.studio import models_api
from kakapo.studio.conversation import director


@pytest.mark.parametrize(("folder", "label"), [
    ("MOSS 4B", "Director 4B"),
    ("MOSS 12B", "Director 12B"),
    ("moss-audio-4b", "Director 4B"),
    ("MOSS_12B", "Director 12B"),
    ("Gemma 4 12B IT", "Gemma 4 12B IT"),
    ("MOSS-SoundEffect 2.0", "MOSS-SoundEffect 2.0"),
    ("MOSS 4B custom", "MOSS 4B custom"),
    ("OpenMOSS-Team--MOSS-Audio-4B-Instruct", "OpenMOSS-Team--MOSS-Audio-4B-Instruct"),
])
def test_local_model_label(tmp_path, monkeypatch, folder, label):
    path = tmp_path / folder
    path.mkdir()
    monkeypatch.setattr(config, "llm_path", lambda: path)
    monkeypatch.setattr(config, "llm_folders", lambda: [path])
    monkeypatch.setattr(director.steps, "chosen", lambda step: None)
    option = models_api._folder_option(path, path.resolve())
    assert option["label"] == director.selected() == llm_providers.Folder.label(str(path)) == label
    assert option["loaded"] and Path(option["id"]) == path
    assert llm_providers.Folder.options() == [(str(path), label)]
