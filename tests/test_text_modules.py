"""Model setup must verify the small upstream text modules before making them importable."""
import hashlib

import pytest

from kakapo import models
from kakapo.runtime import text_modules as tm


def test_text_setup_pins_bytes_is_offline_on_reuse_and_rejects_damage(tmp_path, monkeypatch):
    source = b"def render_source_text(text): return text\n"
    files = {"src/dots_tts/data/edit_instruction.py": source, "LICENSE": b"terms"}
    hashes = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
    revision = tm.SOURCES["edit"][1]
    monkeypatch.setitem(tm.SOURCES, "edit", ("vs_dots_text", revision, hashes))

    def fetch(url):
        prefix = f"https://raw.githubusercontent.com/{revision}/"
        assert url.startswith(prefix)
        return files[url.removeprefix(prefix)]

    with pytest.raises(ValueError, match="Checksum"):
        tm.install(tmp_path, "edit", lambda _: b"untrusted")
    assert not list(tmp_path.iterdir())
    tm.install(tmp_path, "edit", fetch)
    assert tm.ready(tmp_path, "edit")
    tm.install(tmp_path, "edit", lambda _: pytest.fail("downloaded again"))
    folder = tmp_path / "vs_dots_text"
    assert (folder / "LICENSE").read_bytes() == files["LICENSE"]
    module = folder / "__init__.py"
    module.write_bytes(b"damaged")
    assert not tm.ready(tmp_path, "edit")
    tm.install(tmp_path, "edit", fetch)
    assert module.read_bytes() == source


def test_index_front_only_uses_two_text_helpers():
    front = b"from indextts.utils.common import tokenize_by_CJK_char, de_tokenized_by_CJK_char\n"
    common = b"import torch\ndef tokenize_by_CJK_char(s): return s\ndef unrelated(): pass\ndef de_tokenized_by_CJK_char(s): return s\n"
    source = tm._index_front(front, common)
    assert b"import torch" not in source and b"unrelated" not in source
    assert source.count(b"def ") == 2
    with pytest.raises(ValueError, match="Unexpected"):
        tm._index_front(front, b"import torch")


def test_existing_edit_worker_can_add_just_the_text_module(monkeypatch):
    monkeypatch.setenv("KAKAPO_BACKEND", "mlx")
    assert models.package_commands("edit") == [[models.env_python("edit"), "-I", tm.__file__, "edit"]]
