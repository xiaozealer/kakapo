"""A plugin's variant run by a runtime ([[variant]] runtime, family, adapter: docs/design/ADAPTERS.md): the manifest
rules that check it, and the registry that gives that variant alone its runtime's code and environment."""
import shutil
import tempfile
import unittest
from pathlib import Path

from kakapo.runtime import manifest as mf
from kakapo.runtime import registry as rg
from tests.test_plugin_setup import HAVE_TOML

RT_ID = "kakapo.mlx-audio"


def plugin(**variant):
    """A plugin with an mlx variant run by the mlx-audio runtime, and a CPU variant of its own."""
    v = {"name": "mlx", "backend": "mlx", "memory_gb": 8, "runtime": RT_ID, "family": "fish_drama3",
         "weights": [{"source": "huggingface", "repo": "someone/drama", "size_mb": 10}], **variant}
    v = {k: x for k, x in v.items() if x is not None}
    return {"plugin": {"id": "kakapo.drama-test", "name": "Drama test", "version": "1.0.0", "code_licence": "Apache-2.0"},
            "about": {"en": "x", "zh": "x"}, "licence": {"weights": "mit", "commercial_use": "yes", "outputs": "unrestricted"},
            "variant": [v, {"name": "cpu", "backend": "cpu", "python": "3.13", "entry": ["worker.py"], "lock": "locks/cpu.txt",
                            "memory_gb": 4, "weights": [{"source": "huggingface", "repo": "someone/drama-cpu", "size_mb": 10}]}],
            "op": [{"contract": "speak/1", "languages": ["zh", "en"], "sample_rate": 44100, "voice": {"modes": ["clone"]},
                    "batch": 8}]}


def toml(data):
    def val(x):
        if isinstance(x, str):
            return '"' + x.replace("\\", "\\\\").replace('"', '\\"') + '"'
        if isinstance(x, bool):
            return "true" if x else "false"
        if isinstance(x, (int, float)):
            return str(x)
        if isinstance(x, list):
            return "[" + ", ".join(val(i) for i in x) + "]"
        if isinstance(x, dict):
            return "{" + ", ".join(f"{k} = {val(i)}" for k, i in x.items()) + "}"
        raise TypeError(x)

    out = []
    for table, body in data.items():
        if isinstance(body, list):
            for row in body:
                out.append(f"[[{table}]]")
                out += [f"{k} = {val(x)}" for k, x in row.items()]
        else:
            out.append(f"[{table}]")
            out += [f"{k} = {val(x)}" for k, x in body.items()]
        out.append("")
    return "\n".join(out)


@unittest.skipUnless(HAVE_TOML, "needs tomllib")
class Rules(unittest.TestCase):
    def test_a_variant_may_name_the_runtime_that_runs_it(self):
        m = mf.parse(plugin(adapter="drama.py"), trusted=True)
        v = m.variants[0]
        self.assertEqual((v.runtime, v.family, v.adapter, v.entry, v.lock, v.python), (RT_ID, "fish_drama3", "drama.py", (), "", ""))
        self.assertEqual(m.variants[1].entry, ("worker.py",))  # the plugin's own variant keeps its own code

    def test_what_comes_from_the_runtime_is_not_written_again(self):
        for key, value in (("entry", ["worker.py"]), ("lock", "locks/mlx.txt"), ("python", "3.13"), ("args", ["-x"]),
                           ("env", "speech"), ("no_deps", ["x==1"])):
            with self.subTest(key), self.assertRaises(mf.ManifestError):
                mf.parse(plugin(**{key: value}), trusted=True)

    def test_a_family_and_an_adapter_need_a_runtime_and_stay_in_the_folder(self):
        bad = [dict(runtime=None), dict(runtime="not an id"), dict(family="Not A Name"), dict(adapter="/abs.py"),
               dict(adapter="../x.py"), dict(adapter="x.txt"), dict(backend="remote")]
        for change in bad:
            with self.subTest(change), self.assertRaises(mf.ManifestError):
                mf.parse(plugin(**change), trusted=True)
        model = plugin()
        model["model"] = {"runtime": RT_ID, "family": "fish_drama3"}
        with self.assertRaises(mf.ManifestError):  # a [model] folder has its runtime already
            mf.parse(model, trusted=True)


@unittest.skipUnless(HAVE_TOML, "needs tomllib")
class Registry(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bundled, self.installed = self.tmp / "bundled", self.tmp / "installed"
        self.installed.mkdir()
        shutil.copytree(rg.BUNDLED / RT_ID, self.bundled / RT_ID, ignore=shutil.ignore_patterns("__pycache__"))

    def put(self, root, data, adapter=True):
        folder = root / data["plugin"]["id"]
        (folder / "locks").mkdir(parents=True)
        (folder / "plugin.toml").write_text(toml(data), encoding="utf-8")
        (folder / "worker.py").write_text("", encoding="utf-8")
        (folder / "locks" / "cpu.txt").write_text("", encoding="utf-8")
        if adapter:
            (folder / "drama.py").write_text("RETRY_OFFSETS = (1,)\n", encoding="utf-8")
        return folder

    def reg(self, backend="mlx"):
        return rg.Registry(backend=backend, bundled=self.bundled, installed=self.installed)

    def test_the_variant_gets_its_runtimes_code_and_environment(self):
        folder = self.put(self.bundled, plugin(adapter="drama.py"))
        r = self.reg()
        self.assertEqual(r.problems, [])
        p, rt = r.get("kakapo.drama-test"), r.get(RT_ID)
        self.assertEqual((p.variant.name, p.code_folder, p.variant.entry, p.variant.lock), ("mlx", rt.folder, ("worker.py",), "locks/mlx.txt"))
        self.assertEqual(p.variant.weights[0].repo, "someone/drama")  # its own weights first
        self.assertEqual(p.command("py"), ["py", str(Path(rt.folder) / "worker.py"), "--model", str(folder),
                                           "--family", "fish_drama3", "--adapter", str(folder / "drama.py")])
        self.assertEqual([x.id for x in r.serving("speak/1")].count("kakapo.drama-test"), 1)
        self.assertNotEqual(rg.plugin_stamp(p), rg.files_stamp(p.folder))  # an edit of the runtime's worker restarts it

    def test_its_other_variant_keeps_its_own_code(self):
        folder = self.put(self.bundled, plugin())
        p = self.reg("cpu").get("kakapo.drama-test")
        self.assertEqual((p.variant.name, p.code_folder), ("cpu", str(folder)))
        self.assertEqual(p.command("py"), ["py", str(folder / "worker.py")])

    def test_a_family_with_its_own_lock_gets_it(self):
        self.put(self.bundled, plugin(family="kokoro"))
        self.assertEqual(self.reg().get("kakapo.drama-test").variant.lock, "locks/kokoro.txt")

    def test_an_installed_plugins_adapter_is_refused_but_its_other_variants_stay(self):
        self.put(self.installed, plugin(adapter="drama.py"))
        r = self.reg()
        self.assertEqual(r.get("kakapo.drama-test").variant.name, "cpu")  # the build it has left
        self.assertEqual([x.name for x in r.get("kakapo.drama-test").manifest.variants], ["cpu"])
        self.assertIn("only a plugin bundled", r.problems[0].message)

    def test_an_adapter_must_be_a_file_inside_the_folder(self):
        self.put(self.bundled, plugin(adapter="missing.py"), adapter=False)
        r = self.reg()
        self.assertEqual([x.name for x in r.get("kakapo.drama-test").manifest.variants], ["cpu"])
        self.assertTrue(r.problems)

    def test_a_missing_runtime_leaves_the_variant_out(self):
        shutil.rmtree(self.bundled / RT_ID)
        self.put(self.bundled, plugin())
        r = self.reg()
        self.assertEqual([x.name for x in r.get("kakapo.drama-test").manifest.variants], ["cpu"])
        self.assertIn("not a runtime here", " ".join(x.message for x in r.problems))


if __name__ == "__main__":
    unittest.main()
