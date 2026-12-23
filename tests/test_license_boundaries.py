"""Keep distribution terms, public guidance and the independent SDK in sync."""
import ast
import json
import os
import shutil
import subprocess
import tomllib
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SDK = ROOT / "sdk"
CORE = ROOT / "src" / "kakapo"


def test_studio_and_sdk_declarations():
    agpl = (ROOT / "LICENSE").read_text()
    apache = (SDK / "LICENSE").read_bytes()
    assert "GNU AFFERO GENERAL PUBLIC LICENSE" in agpl and "Version 3, 19 November 2007" in agpl
    assert b"Apache License" in apache and b"Version 2.0, January 2004" in apache
    for copy in ("sdk/template/LICENSE", "sdk/kakapo_plugin/LICENSE",
                 "src/kakapo/plugins/generic.http-speech/LICENSE"):
        assert (ROOT / copy).read_bytes() == apache
    metadata = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert {"AGPL-3.0-only", "Apache-2.0"} <= set(metadata["license"].split(" AND "))
    assert {"LICENSE", "NOTICE", "sdk/LICENSE", "docs/LICENSING-SCOPE.md"} <= set(metadata["license-files"])
    assert json.loads((ROOT / "frontend/package.json").read_text())["license"] == "AGPL-3.0-only"
    for path in ("README.md", "README_zh-CN.md", "NOTICE", "docs/CLA.md", "docs/LICENSING-SCOPE.md", ".github/CONTRIBUTING.md"):
        text = (ROOT / path).read_text()
        assert "AGPL-3.0-only" in text and "Apache-2.0" in text, path


def test_sdk_has_no_studio_imports_and_schemas_match():
    for path in SDK.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_bytes(), str(path))):
            if isinstance(node, ast.Import):
                assert not any(a.name.split(".")[0] == "kakapo" for a in node.names), path
            if isinstance(node, ast.ImportFrom) and not node.level:
                assert (node.module or "").split(".")[0] != "kakapo", path
    schemas = SDK / "conformance/vs_conformance/schemas"
    assert {p.name: p.read_bytes() for p in schemas.glob("*.json")} == {p.name: p.read_bytes() for p in (CORE / "ops").glob("*.json")}
    for path in (SDK / "kakapo_plugin/_vs_worker.py", CORE / "runtime/manifest_rules.py", CORE / "tts/degree.py"):
        assert path.read_text().startswith("# SPDX-License-Identifier: Apache-2.0")


def test_director_code_is_studio_and_weights_have_their_own_terms():
    for variant in ("0.8b", "2b"):
        path = CORE / "plugins" / f"kakapo.director-{variant}" / "plugin.toml"
        manifest = tomllib.loads(path.read_text())
        assert manifest["plugin"]["code_licence"] == "AGPL-3.0-only"
        assert manifest["licence"]["weights"] == "Apache-2.0"


@pytest.mark.skipif(os.name != "posix" or not shutil.which("zip"), reason="the installer requires bash and zip")
def test_release_installer_names_its_source_and_carries_both_licenses(tmp_path):
    for name in ("scripts/make_release.sh", "scripts/install.sh", "LICENSE", "NOTICE", "sdk/LICENSE", "docs/LICENSING-SCOPE.md"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, tmp_path / name)
    subprocess.run(["bash", "scripts/make_release.sh", "v1.2.3"], check=True, cwd=tmp_path, env={**os.environ, "GITHUB_REPOSITORY": "example/kakapo"})
    with zipfile.ZipFile(tmp_path / "dist/Install-Kakapo-v1.2.3.zip") as bundle:
        assert b"https://github.com/example/kakapo/tree/v1.2.3" in bundle.read("SOURCE.txt")
        assert b"KAKAPO_REF:-v1.2.3" in bundle.read("Install Kakapo.command")
        for name in ("LICENSE", "NOTICE", "sdk/LICENSE", "docs/LICENSING-SCOPE.md"):
            assert bundle.read(name) == (ROOT / name).read_bytes()
