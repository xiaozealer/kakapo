"""Install the pinned, pure Python text front ends in their MLX workers during setup.

This script runs under the worker's own Python with the standard library only.
Neither the Studio wheel nor the IndexTTS plugin contains upstream Python files.
"""
import ast
import hashlib
import os
import sys
import sysconfig
import tempfile
import urllib.request
from pathlib import Path

# The full upstream distributions have incompatible Python or PyTorch requirements.
SOURCES = {
    "edit": ("vs_dots_text", "studio-dots-ai/dots.tts/4cf7d6b13f42066f97784e7d7cf2a9ed5f956997", {
        "src/dots_tts/data/edit_instruction.py": "918ebd7b3bd18b3ff5ed79ed119f9d105bfc8167c6dd67ad27ba573b209d7f72",
        "LICENSE": "d4f4eb4ef1480fed48420b88bcbd887c90f0fee416ad7f2f5e5b165857a7b410",
    }),
    "speech": ("vs_index_text", "index-tts/index-tts/d9e41aac89fd00b3d71497fddb287b7f24613712", {
        "indextts/utils/front.py": "df62a817c3e1b540ed62645850278df0463f934c562c1f3f50b85c2c05fc543d",
        "indextts/utils/common.py": "ba981ca5808641fecc542c7628c5ab80356591c03bef568dc679551c50fa06b3",
        "LICENSE": "53875532237e0a97b17a41721556ff57e93193fc566e48c3a0febe6e35bb5343",
        "LICENSE_ZH.txt": "366175ecf329274358801b8365922677c52f25e643dcf00f0bc15857b5b2777f",
    }),
}


def _fetch(url):
    with urllib.request.urlopen(url, timeout=30) as response:
        return response.read(1 << 20)


def _index_front(front, common):
    """Use just the two CJK functions from common.py, whose top-level imports require torch."""
    names = ("tokenize_by_CJK_char", "de_tokenized_by_CJK_char")
    line = "from indextts.utils.common import " + ", ".join(names)
    code = common.decode()
    functions = {f.name: ast.get_source_segment(code, f) for f in ast.parse(code).body
                 if isinstance(f, ast.FunctionDef) and f.name in names}
    if functions.keys() != set(names) or front.count(line.encode()) != 1:
        raise ValueError("Unexpected IndexTTS text helpers")
    return front.replace(line.encode(), "\n\n".join(functions.values()).encode())


def _module_digest(env):
    if env == "speech":
        return "3ee57e0fcd67079dec54e39bc168f7fe7aac4fe4e2f54c4265b70c7179ea2a7d"
    return SOURCES[env][2]["src/dots_tts/data/edit_instruction.py"]


def ready(site, env):
    name, revision, files = SOURCES[env]
    folder = site / name
    try:
        return ((folder / "source").read_bytes() == revision.encode()
                and hashlib.sha256((folder / "__init__.py").read_bytes()).hexdigest() == _module_digest(env)
                and all((folder / f).is_file() for f in files if f.startswith("LICENSE")))
    except OSError:
        return False


def install(site, env, fetch=_fetch):
    name, revision, files = SOURCES[env]
    if ready(site, env):
        return
    data = {}
    for path, digest in files.items():
        raw = fetch(f"https://raw.githubusercontent.com/{revision}/{path}")
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError(f"Checksum mismatch for {revision}/{path}")
        data[Path(path).name] = raw
    source = data["edit_instruction.py"] if env == "edit" else _index_front(data["front.py"], data["common.py"])
    if hashlib.sha256(source).hexdigest() != _module_digest(env):
        raise ValueError(f"Unexpected text module for {revision}")
    compile(source, name, "exec")
    # Validate everything before publishing. Write the revision last so interrupted setup is retried.
    folder = site / name
    folder.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=site) as temp:
        outputs = {f: b for f, b in data.items() if f.startswith("LICENSE")}
        for filename, body in {**outputs, "__init__.py": source, "source": revision.encode()}.items():
            path = Path(temp) / filename
            path.write_bytes(body)
            os.replace(path, folder / filename)


if __name__ == "__main__":
    if sys.prefix == sys.base_prefix:
        raise SystemExit("Text modules require a virtual environment.")
    install(Path(sysconfig.get_path("purelib")), sys.argv[1])
