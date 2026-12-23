"""The MLX editor (the dots.tts-edit plugin's mlx_backend.py and dots_mlx/): free of PyTorch, the variant picked on a
Mac, and reading instructions as the page writes them. The model itself is checked against the PyTorch release by a
separate parity check (it needs the weights and the Apple GPU); the service around it is tests/test_edit_service.py."""
import importlib.util
import re
import unittest
from pathlib import Path

from kakapo import speech_edit as S
from kakapo.runtime import registry as rg

FOLDER = Path(__file__).resolve().parent.parent / "src" / "kakapo" / "plugins" / "dots.tts-edit"


class NoTorchTest(unittest.TestCase):
    def test_only_the_converter_mentions_pytorch(self):
        files = [FOLDER / "mlx_backend.py"] + [p for p in (FOLDER / "dots_mlx").glob("*.py") if p.name != "convert.py"]
        offenders = []
        for path in files:
            for line in path.read_text(encoding="utf-8").splitlines():
                if re.match(r"(import|from)\s+(torch|torchaudio|transformers|librosa|dots_tts)\b", line.strip()):
                    offenders.append(path.name)
        self.assertEqual(offenders, [])


class VariantTest(unittest.TestCase):
    def test_a_mac_gets_the_mlx_variant_and_linux_the_makers_runtime(self):
        mac = rg.load(backend="mlx", platform="darwin-arm64", installed=False).get("dots.tts-edit")
        linux = rg.load(backend="cuda", platform="linux-x86_64", installed=False).get("dots.tts-edit")
        self.assertEqual((mac.variant.name, mac.variant.env, mac.variant.weights[0].folder), ("mlx", "edit", ("dots_mlx_weights",)))
        self.assertEqual((linux.variant.name, linux.variant.env, linux.variant.weights[0].store), ("cuda", "edit", "cache"))
        self.assertEqual(mac.command("py"), ["py", str(FOLDER / "worker.py")])


class InstructionTest(unittest.TestCase):
    @unittest.skipUnless(importlib.util.find_spec("vs_dots_text"), "requires the installed MLX editing text module")
    def test_the_worker_reads_the_words_the_page_expects(self):
        import vs_dots_text as ei

        line = "I never said she stole my money."
        for text, ops in [(line, [{"kind": "rate", "start": 8, "end": 31, "factor": 0.7}, {"kind": "insert", "start": 31, "end": 31, "text": " again"}]),
                          (line, [{"kind": "delete", "start": 2, "end": 8}, {"kind": "emotion", "start": 17, "end": 22, "type": "sad", "level": 2}]),
                          ("我心里又喜又怕，伸手要拉她过来。", [{"kind": "replace", "start": 4, "end": 5, "text": "怒"}]),
                          ("你好，我是小明。", [{"kind": "insert", "start": 0, "end": 0, "text": "嗯，"}])]:
            c = S.compile_edit(text, ops)
            self.assertEqual(ei.render_target_text(c["instruction"]), c["target_text"])
            self.assertEqual(ei.render_source_text(c["instruction"]), text)
        self.assertFalse(ei.resolve_edit_use_xvector("auto", '<emo type="sad" level="2">x</emo>'))
        self.assertTrue(ei.resolve_edit_use_xvector("auto", '<sub targ="b">a</sub>'))

    def test_the_host_reads_the_plugins_own_lowering(self):
        self.assertEqual(Path(S.LOWERING), FOLDER / "lowering.py")
        self.assertIs(S.EditError, S._lowering().EditError)
        self.assertNotIn("kakapo", (FOLDER / "lowering.py").read_text(encoding="utf-8").split('"""', 2)[2])


if __name__ == "__main__":
    unittest.main()
