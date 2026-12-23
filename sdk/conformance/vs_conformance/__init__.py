"""The Kakapo conformance kit: a fake host that runs a plugin's worker through protocol v1. Standard library only.

    python -m vs_conformance <plugin folder>          (with sdk/conformance on the path)
    from vs_conformance import run; report = run(plugin_dir)

The schemas it checks against are copies of src/kakapo/ops/*.json in schemas/ (a test keeps them identical), so
the kit works without the studio installed. So is manifest_rules.py, the studio's own rules of plugin.toml
(src/kakapo/runtime/manifest_rules.py, byte for byte; scripts/sync_rules.py writes it): a manifest passes here
when the studio reads it (only a variant's `env`, one of the studio's environments, is taken by any name here).
"""
from .kit import Check, Report, baseline_note, read_manifest, read_pins, read_recipes, run

__all__ = ["Check", "Report", "baseline_note", "read_manifest", "read_pins", "read_recipes", "run"]
