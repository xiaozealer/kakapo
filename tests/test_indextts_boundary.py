"""The IndexTTS port (bilibili Model Use License) lives in its own package,
outside the source checkout. Studio reaches it only through a separate process."""
import ast
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "src" / "kakapo"
PACKAGE = "vs_indextts"


def _imports_package(node):
    if isinstance(node, ast.Import):
        return any(a.name == PACKAGE or a.name.startswith(PACKAGE + ".") for a in node.names)
    if isinstance(node, ast.ImportFrom) and not node.level:
        return (node.module or "") == PACKAGE or (node.module or "").startswith(PACKAGE + ".")
    return False


class IndexTTSBoundaryTest(unittest.TestCase):
    def test_the_indextts_port_is_not_in_the_core(self):
        self.assertFalse((ROOT / "external/kakapo-indextts").exists())
        self.assertFalse(list(CORE.rglob("vs_indextts")))
        retired = CORE / "tts" / "mlx_backend"
        # Switching branches can leave ignored bytecode from the former package.
        self.assertEqual([p for p in retired.rglob("*") if p.is_file() and "__pycache__" not in p.parts], [])
        self.assertEqual(sorted(p.relative_to(ROOT).as_posix() for p in CORE.rglob("LICENSE_INDEXTTS")), [])

    def test_the_core_never_imports_the_optional_worker(self):
        offenders = []
        for path in sorted(CORE.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
            offenders += [f"{path.relative_to(ROOT)}:{node.lineno}" for node in ast.walk(tree) if _imports_package(node)]
        self.assertEqual(offenders, [])


    def test_worker_opt_in_controls_all_entry_points(self):
        import os
        import tempfile

        from kakapo import cli, config, models
        from kakapo.runtime import registry, worker_envs
        from tests.helpers import optional_worker_fixture

        def check(enabled):
            reg = registry.load(installed=False)
            self.assertEqual(reg.problems, [])
            self.assertEqual(reg.get("indexteam.indextts2") is not None, enabled)
            self.assertEqual("indextts-2.0" in models.BY_ID, enabled)
            self.assertEqual("speech" in models.envs(), enabled)
            self.assertEqual("worker.speech" in worker_envs.environments(), enabled)
            self.assertEqual("convert" in dict(cli._worker_commands()), enabled)
            self.assertNotEqual(models.default_speech(), "indextts-2.0")
            self.assertEqual(config.speech_model(), "2.0" if enabled else models.default_speech())
            if not enabled:
                with self.assertRaisesRegex(RuntimeError, "KAKAPO_PACKAGES"):
                    models.env_commands("speech")

        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, KAKAPO_WORKSPACE=tmp, KAKAPO_SPEECH="2.0"):
            os.environ.pop("KAKAPO_SPEECH_PYTHON", None)
            for backend in ("mlx", "cuda"):
                os.environ["KAKAPO_BACKEND"] = backend
                os.environ.pop("KAKAPO_PACKAGES", None)
                check(False)
                os.environ["KAKAPO_PACKAGES"] = "relative"
                check(False)
                root = Path(tmp) / backend
                os.environ["KAKAPO_PACKAGES"] = str(root / "packages")
                check(False)
                optional_worker_fixture(root)
                check(True)
                site = Path(models.env_python("speech")).parents[1] / "lib/python3.13/site-packages"
                (site / "kakapo_indextts-0.4.0.dist-info").mkdir(parents=True)
                self.assertFalse(models.package_ready("speech"))  # orphaned editable install
                (root / "packages/kakapo-indextts/src/vs_indextts/speak_worker.py").unlink()
                check(False)

    def test_shared_runtimes_offer_no_implicit_index_download(self):
        for family in ("kakapo.mlx-audio", "kakapo.audio-cpp"):
            text = (CORE / "plugins" / family / "families.toml").read_text().lower()
            self.assertNotIn("indextts", text.replace("_", "").replace("-", ""))
