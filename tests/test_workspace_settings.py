"""Persistence contracts shared by Studio, command-line steps and project files."""
import json
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest

from kakapo.settings import WorkspaceSettings
from kakapo.storage import atomic_write, read_json, write_json


def test_failed_writes_never_replace_the_previous_document(tmp_path):
    path = tmp_path / "嵌套" / "记录.json"
    write_json(path, {"title": "清晨"})
    with pytest.raises(TypeError):
        write_json(path, {"bad": object()})
    with patch("kakapo.storage.os.replace", side_effect=OSError("disk full")), pytest.raises(OSError, match="disk full"):
        atomic_write(path, b"new")
    assert list(path.parent.iterdir()) == [path]
    assert read_json(path, None) == {"title": "清晨"}


def test_settings_merge_parallel_writers_and_keep_unknown_keys(tmp_path):
    settings = WorkspaceSettings(tmp_path)
    settings.update(direction=0.6, extra={"preserve": True})

    def save(i):
        other = WorkspaceSettings(tmp_path)
        if i % 2:
            other.choose_step(str(i), f"plugin.{i}")
        else:
            other.update(**{str(i): i})

    with ThreadPoolExecutor(max_workers=8) as writers:
        list(writers.map(save, range(20)))
    settings.choose_step("1", None)
    values = settings.read()
    assert values.pop("steps") == {str(i): f"plugin.{i}" for i in range(3, 20, 2)}
    assert values == {"direction": 0.6, "extra": {"preserve": True}, **{str(i): i for i in range(0, 20, 2)}}


@pytest.mark.parametrize("invalid", ['{"llm_path":', "[]", '{"steps": []}'])
def test_invalid_settings_are_preserved_for_recovery(tmp_path, invalid):
    settings = WorkspaceSettings(tmp_path)
    settings.path.parent.mkdir(parents=True)
    settings.path.write_text(invalid)
    with pytest.raises(ValueError):
        settings.choose_step("asr", "listener")
    assert settings.path.read_text() == invalid
    settings.path.unlink()
    settings.update(batch=2)
    assert json.loads(settings.path.read_text()) == {"batch": 2}
