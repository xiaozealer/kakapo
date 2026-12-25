"""A plugin's manifest (plugin.toml), read and checked into plain objects.

The rules (every key, its allowed values and its default, [variant_defaults], the objects a manifest is read into) are
in runtime/manifest_rules.py, which the conformance kit carries a byte-identical copy of: the studio and the kit judge a
manifest by one definition. This module adds what only the studio has: reading the file, and the studio's own
environments (models.ENV_HOMES) that a variant's `env` must name.

Every problem is a ManifestError whose message is one plain sentence naming the file and the key.
"""
from __future__ import annotations

import tomllib
from pathlib import Path

from . import manifest_rules as _rules
from .manifest_rules import *  # noqa: F401,F403 - the objects, constants and helpers, as this module always had them
from .manifest_rules import Manifest, ManifestError, current_platform


def unavailable(name, variants, here=None):
    """Explain the builds a plugin actually ships, including platform-limited CPU builds."""
    here = here or current_platform()
    labels = {"darwin-arm64": ("Apple-silicon Mac", "Apple 芯片 Mac"),
              "linux-x86_64": ("Linux x86-64 / WSL2", "Linux x86-64 / WSL2"),
              "windows-x86_64": ("Windows x86-64", "Windows x86-64")}

    def builds(index):
        def label(v):
            systems = ", ".join(labels.get(x, (x, x))[index] for x in v.platforms)
            return f"{v.backend.upper()} ({systems})" if systems else v.backend.upper()

        return " · ".join(dict.fromkeys(label(v) for v in variants))

    en = f"{name} has no compatible build for this setup ({here})."
    zh = f"{name} 没有适合当前环境（{here}）的版本。"
    if variants:
        en += f" Available builds — {builds(0)}."
        zh += f" 可用版本：{builds(1)}。"
    return {"en": en, "zh": zh}


def parse(data: dict, file="plugin.toml", envs=None, trusted=True) -> Manifest:
    """A manifest from its parsed TOML, its defaults filled in. envs: the studio's own environments by backend (default
    models.ENV_HOMES). trusted: False for a plugin that is not bundled with the studio, whose weights `folder` may then
    name only one of FOLDER_FUNCTIONS."""
    if envs is None:
        from kakapo import models  # here: only a manifest that names an env needs them

        envs = models.ENV_HOMES
    return _rules.parse(data, file, envs, trusted)


def load(path, envs=None, trusted=True, platform=None) -> Manifest:
    """Read and check a plugin.toml (or the plugin.toml in a folder), as `platform` (default: this computer) has it
    (Manifest.on). trusted: as for parse()."""
    path = Path(path)
    if path.is_dir():
        path = path / "plugin.toml"
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except FileNotFoundError:
        raise ManifestError(path, "the file", "does not exist") from None
    except OSError as e:
        raise ManifestError(path, "the file", f"cannot be read ({e.strerror or e})") from None
    except tomllib.TOMLDecodeError as e:
        raise ManifestError(path, "the file", f"is not valid TOML ({e})") from None
    return parse(data, path, envs, trusted).on(platform)
