"""Choosing a model for the user: filters (capability, licence policy, platform, memory), order, and the reason."""
import copy
import unittest

from kakapo.runtime import manifest as mf
from kakapo.runtime import select as sel

BASE = {
    "plugin": {"id": "acme.small", "name": "Small", "version": "1.0.0", "protocol": 1, "code_licence": "Apache-2.0"},
    "about": {"en": "Speaks.", "zh": "说话。"},
    "licence": {"weights": "Apache-2.0", "commercial_use": "yes", "outputs": "unrestricted", "acceptance": False, "verified": True,
                "hosted_service": "yes"},
    "variant": [{"name": "mlx", "backend": "mlx", "platforms": ["darwin-arm64"], "python": "3.11", "lock": "l.txt", "entry": "w.py",
                 "memory_gb": 8, "weights": [{"source": "huggingface", "repo": "acme/small", "size_mb": 4000}]}],
    "op": [{"contract": "speak/1", "languages": ["zh", "en"], "voice": {"modes": ["clone"]},
            "direction": {"style_text": "native", "mood": "emulated", "events": "none"}}],
}


def plugin(pid, name=None, memory=8, quality=None, licence=None, backend="mlx", platforms=("darwin-arm64",), contract="speak/1",
           direction=None, languages=("zh", "en"), modes=("clone",), size_mb=4000):
    d = copy.deepcopy(BASE)
    d["plugin"].update(id=pid, name=name or pid.split(".")[1].title())
    d["licence"].update(licence or {})
    v = d["variant"][0]
    v.update(memory_gb=memory, backend=backend, platforms=list(platforms))
    v["weights"][0]["size_mb"] = size_mb
    o = d["op"][0]
    o.update(contract=contract, languages=list(languages), voice={"modes": list(modes)})
    if direction is not None:
        o["direction"] = direction
    if quality is not None:
        o["quality"] = quality
    return mf.parse(d, f"/plugins/{pid}/plugin.toml", envs={})


SMALL = plugin("acme.small", "Small", memory=8)
BIG = plugin("acme.big", "Big", memory=27, quality=0.9)
MID = plugin("acme.mid", "Mid", memory=11, quality=0.5)
NONCOM = plugin("acme.noncom", "Noncom", memory=4, licence={"commercial_use": "no", "outputs": "non-commercial"})
EDITOR = plugin("acme.editor", "Editor", memory=5, contract="edit_speech/1")


def choose(op="speak", needs=(), plugins=(SMALL, BIG, MID), policy="personal", backend="mlx", platform="darwin-arm64", budget=40.0,
           installed=(), **kw):
    return sel.choose(op, needs, list(plugins), policy, backend, platform, budget, set(installed), **kw)


class Order(unittest.TestCase):
    def test_installed_first(self):
        c = choose(installed={"acme.small"})
        self.assertIs(c.plugin, SMALL)
        self.assertEqual(c.variant.name, "mlx")
        self.assertTrue(c and c.auto)

    def test_saved_preference_waits_for_setup_when_a_ready_match_exists(self):
        result = choose(preferred="acme.big", installed={"acme.small"})
        self.assertIs(result.plugin, SMALL)
        self.assertTrue(result.auto)
        self.assertIs(choose(preferred="acme.big", installed={"acme.small", "acme.big"}).plugin, BIG)

    def test_then_quality_then_memory(self):
        self.assertIs(choose().plugin, BIG)  # nothing installed: the best
        self.assertIs(choose(installed={"acme.small", "acme.mid"}).plugin, MID)  # among installed, quality
        tie = [plugin("acme.a", memory=9), plugin("acme.b", memory=6), plugin("acme.c", memory=7)]
        self.assertEqual(choose(plugins=tie).plugin.id, "acme.b")  # no quality: less memory
        self.assertEqual(choose(plugins=[SMALL, MID]).plugin, MID)  # a quality beats none

    def test_the_steps_default_comes_before_a_smaller_newcomer(self):
        """A plugin added later and smaller (neither has a quality) does not replace the one the studio's step uses."""
        both = {"acme.small", "acme.mid"}
        tie = [plugin("acme.rows", memory=9), plugin("acme.new", memory=0.5)]
        self.assertEqual(choose(plugins=tie, installed={"acme.rows", "acme.new"}).plugin.id, "acme.new")  # without: smaller wins
        c = choose(plugins=tie, installed={"acme.rows", "acme.new"}, default="acme.rows")
        self.assertEqual(c.plugin.id, "acme.rows")
        self.assertEqual(c.reason["en"], "Using Rows: it fits in the 40 GB free here and it is already installed.")  # not "as chosen"
        self.assertIs(choose(installed=both, default="acme.small").plugin, SMALL)  # before a higher quality too
        self.assertIs(choose(installed={"acme.mid"}, default="acme.small").plugin, MID)  # installed comes first
        self.assertIs(choose(plugins=[SMALL, MID], installed=both, default="acme.small", budget=7).plugin, None)  # nothing fits
        self.assertIs(choose(installed=both, default="acme.big", budget=17).plugin, MID)  # a default that does not fit: the ranking
        self.assertIs(choose(installed=both, default="acme.small", preferred="acme.mid").plugin, MID)  # a choice by hand wins

    def test_memory_budget(self):
        self.assertIs(choose(budget=17).plugin, MID)
        self.assertIs(choose(budget=8).plugin, SMALL)
        self.assertIs(choose(budget=None).plugin, BIG)

    def test_works_with_registry_plugins(self):
        class P:  # what the registry gives: a manifest, a variant
            def __init__(self, m):
                self.manifest, self.variant = m, m.variants[0]

        ps = [P(SMALL), P(BIG)]
        self.assertIs(choose(plugins=ps, budget=10).plugin, ps[0])


class Filters(unittest.TestCase):
    def test_operation(self):
        self.assertIs(choose("edit_speech", plugins=[SMALL, EDITOR]).plugin, EDITOR)
        self.assertIs(choose("edit_speech/1", plugins=[SMALL, EDITOR]).plugin, EDITOR)

    def test_needs(self):
        words = plugin("acme.words", memory=20, direction={"style_text": "native", "events": "native"})
        clips = plugin("acme.clips", memory=5, direction={"style_text": "none", "exemplar": "native"})
        self.assertIs(choose(needs={"events"}, plugins=[words, clips]).plugin, words)
        self.assertIs(choose(needs={"exemplar"}, plugins=[words, clips]).plugin, clips)
        self.assertIs(choose(needs={"mood"}, plugins=[SMALL, words]).plugin, SMALL)  # emulated counts
        fr = plugin("acme.fr", languages=("fr",))
        self.assertIs(choose(needs={"lang:fr"}, plugins=[SMALL, fr]).plugin, fr)
        one = plugin("acme.one", memory=2, languages=("zh",))  # smaller, but hears one language: it cannot find out which
        self.assertIs(choose(needs={sel.DETECT}, plugins=[one, SMALL]).plugin, SMALL)
        none = choose(needs={sel.DETECT}, plugins=[one])
        self.assertIsNone(none.plugin)
        self.assertIn("none supports finding out the language", none.reason["en"])
        designer = plugin("acme.designer", modes=("design",))
        self.assertIs(choose(needs={"voice:design"}, plugins=[SMALL, designer]).plugin, designer)

    def test_platform_and_backend(self):
        cuda = plugin("acme.cuda", backend="cuda", platforms=("linux-x86_64",))
        anyp = plugin("acme.cpu", backend="cpu", platforms=())
        self.assertIs(choose(backend="cuda", platform="linux-x86_64", plugins=[SMALL, cuda]).plugin, cuda)
        self.assertIs(choose(plugins=[SMALL, cuda]).plugin, SMALL)
        self.assertIs(choose(backend="cuda", platform="darwin-arm64", plugins=[cuda, anyp]).plugin, anyp)  # a CPU variant runs anywhere

    def test_policies(self):
        cond = plugin("acme.cond", memory=3, licence={"commercial_use": "conditional", "outputs": "unrestricted", "hosted_service": "no"})
        unverified = plugin("acme.unver", memory=2, licence={"verified": False})
        local = plugin("acme.local", memory=1, licence={"hosted_service": "no"})
        everyone = [SMALL, NONCOM, cond, unverified, local]
        self.assertIs(choose(plugins=everyone, policy="personal").plugin, local)
        self.assertIs(choose(plugins=everyone, policy="commercial-safe").plugin, local)
        self.assertIs(choose(plugins=everyone, policy="hosted").plugin, SMALL)
        self.assertIs(choose(plugins=[SMALL, cond], policy="commercial-safe", attested={"acme.cond"}).plugin, cond)
        self.assertIs(choose(plugins=[SMALL, cond], policy="commercial-safe").plugin, SMALL)
        self.assertIs(choose(plugins=[SMALL, cond], policy="hosted", attested={"acme.cond"}).plugin, SMALL)
        with self.assertRaises(ValueError):
            choose(policy="anything goes")

    def test_allowed(self):
        self.assertTrue(sel.allowed(NONCOM, "personal"))
        self.assertFalse(sel.allowed(NONCOM, "commercial-safe"))
        self.assertTrue(sel.allowed(SMALL, "hosted"))


class NothingFits(unittest.TestCase):
    def check(self, c, en, zh):
        self.assertIsNone(c.plugin)
        self.assertIsNone(c.variant)
        self.assertFalse(c)
        self.assertIn(en, c.reason["en"])
        self.assertIn(zh, c.reason["zh"])

    def test_no_plugin_for_the_operation(self):
        self.check(choose("separate"), "No model here can do this", "没有能做这件事的模型")
        self.check(choose(plugins=[]), "No model here can do this", "没有能做这件事的模型")

    def test_nothing_with_the_capability(self):
        self.check(choose(needs={"pitch"}), "none supports pitch", "pitch")

    def test_nothing_the_policy_allows(self):
        self.check(choose(plugins=[NONCOM], policy="commercial-safe"), "excluded by the commercial-safe licence setting", "可商用")

    def test_nothing_for_this_computer(self):
        self.check(choose(backend="cuda", platform="linux-x86_64"), "runs on this computer", "这台电脑")

    def test_nothing_fits_in_memory(self):
        self.check(choose(budget=6), "more memory than the 6 GB free here (the smallest needs 8 GB)", "6 GB")


class Reason(unittest.TestCase):
    def test_reason_sentence(self):
        c = choose(installed={"acme.small"}, budget=11, policy="commercial-safe")
        self.assertEqual(c.reason["en"], "Using Small: it fits in the 11 GB free here, it may be used commercially and it is already installed.")
        self.assertEqual(c.reason["zh"], "使用 Small：能放进这里可用的 11 GB 内存，可以商用，已经安装。")
        c = choose(budget=None)
        self.assertEqual(c.reason["en"], "Using Big: it needs a 4.0 GB download.")

    def test_preferred(self):
        c = choose(preferred="acme.small")
        self.assertIs(c.plugin, SMALL)
        self.assertTrue(c.reason["en"].startswith("Using Small, as chosen:"))
        c = choose(preferred="acme.big", budget=17)
        self.assertIs(c.plugin, MID)
        self.assertTrue(c.reason["en"].endswith("; Big, the one chosen, needs 27 GB."), c.reason["en"])
        self.assertIn("你选的 Big 需要 27 GB 内存", c.reason["zh"])
        c = choose(preferred="acme.noncom", plugins=[SMALL, NONCOM], policy="commercial-safe")
        self.assertIn("Noncom, the one chosen, is excluded by the commercial-safe licence setting", c.reason["en"])
        c = choose(preferred="acme.gone")
        self.assertIn("acme.gone, the one chosen, is not available", c.reason["en"])

    def test_every_reason_is_one_sentence(self):
        for c in (choose(), choose(budget=1), choose(installed={"acme.mid"}, preferred="acme.big", budget=12)):
            self.assertEqual(c.reason["en"].count(". "), 0, c.reason["en"])
            self.assertTrue(c.reason["en"].endswith("."))
            self.assertTrue(c.reason["zh"].endswith("。"))


if __name__ == "__main__":
    unittest.main()
