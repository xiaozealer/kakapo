"""Nothing heavy is loaded or imported until it is used."""
import subprocess
import sys
import unittest
from unittest import mock

from kakapo import speech_models


class LazyScorerTest(unittest.TestCase):
    def test_each_model_loads_on_first_use_only(self):
        loads = []
        with mock.patch.object(speech_models, "load_utmos", lambda: (loads.append("utmos") or (lambda y: 3.0), "cpu")), \
                mock.patch.object(speech_models.Scorer, "_load", staticmethod(lambda path: [0.0])):
            sc = speech_models.Scorer(asr=False)
            self.assertEqual(loads, [])  # creating it loads nothing
            self.assertEqual((sc.mos("a.wav"), sc.mos("b.wav")), (3.0, 3.0))
            self.assertEqual(loads, ["utmos"])  # once, and no other step's worker was asked
            self.assertIsNone(sc._emotion)
            with self.assertRaises(RuntimeError):
                sc.transcribe("a.wav")  # asr=False


class LazyImportTest(unittest.TestCase):
    def imported_by(self, statement):
        code = f"import sys; {statement}; print(' '.join(m for m in ('torch', 'funasr', 'mlx', 'librosa', 'transformers', 'sklearn') if m in sys.modules))"
        return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.split()

    def test_the_command_line_and_engines_import_no_heavy_library(self):
        self.assertEqual(self.imported_by("import kakapo.cli, kakapo.config, kakapo.llm, kakapo.director, kakapo.script"), [])
        self.assertEqual(self.imported_by("import kakapo.tts.engine, kakapo.tts.base, kakapo.speech_models, kakapo.tools.speak"), [])

    def test_the_studio_server_imports_no_heavy_library(self):
        try:
            import fastapi  # noqa: F401
        except ImportError:
            self.skipTest("needs fastapi")
        self.assertEqual(self.imported_by("import kakapo.studio.server"), [])


if __name__ == "__main__":
    unittest.main()
