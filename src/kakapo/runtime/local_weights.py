"""Import a local copy for the selected plugin variant. Only publish verified files to an unused location."""
from __future__ import annotations

import fnmatch
import os
import re
import tempfile
from pathlib import Path

from kakapo import models
from kakapo.runtime import setup, share, weights


def offline():
    return any(os.getenv(key, "").strip().upper() in {"1", "ON", "YES", "TRUE"}
               for key in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE"))


def target(plugin, workspace):
    """Only model snapshots. Never let a folder replace a worker, shared runtime or custom installer."""
    v = plugin.variant
    if not v or plugin.manifest.runtime or plugin.manifest.catalogue.get("task") == "llm":
        return None
    own = [w for w in v.weights if not w.owner]
    if len(own) != 1:
        return None
    w = own[0]
    if (w.source != "huggingface" or not w.repo or w.shared or w.downloader
            or (w.store and not setup._catalogued(plugin))):
        return None
    if w.store == "cache" and not (w.only or w.skip or w.revision):
        dest = models.cache_folder(w.repo)
    elif w.store == "dir":
        dest = setup._kept_path(w)
    elif not w.store:
        dest = setup._own_path(plugin, w, workspace)
    else:
        return None
    root = setup._models_dir(workspace).resolve()
    if not dest.resolve().is_relative_to(root) or os.path.lexists(dest):
        return None  # never overwrite a partial install or write into a shared cache
    return w, dest


def _inventory(w):
    try:
        info = weights._repo_info(w.repo, w.revision)
    except Exception:
        raise setup.SetupError("Cannot verify files with Hugging Face. Check your connection and repository access.") from None
    if (info.id != w.repo or not re.fullmatch("[a-f0-9]{40}", info.sha or "") or
            (re.fullmatch("[a-fA-F0-9]{7,40}", w.revision) and not info.sha.startswith(w.revision.lower()))):
        raise setup.SetupError("Cannot confirm the model revision.")

    def matches(name, patterns):
        return any(fnmatch.fnmatchcase(name, p + "*" if p.endswith("/") else p) for p in patterns)

    files = {}
    for item in info.siblings:
        name = item.rfilename
        if (w.only and not matches(name, w.only)) or matches(name, w.skip):
            continue
        parts = name.split("/")
        if (any(p in ("", ".", "..", models.DONE_MARK) for p in parts)
                or "\\" in name or parts[0] == ".cache" or name in files):
            raise setup.SetupError("Invalid model file list.")
        files[name] = item
    if not files:
        raise setup.SetupError("The selected revision does not contain the required files.")
    return info.sha, files


def _copy(src, dst, item, stop):
    """Allow Hub snapshot links into the local blob store. Never follow arbitrary directory links."""
    file = src / item.rfilename
    real = file.resolve()
    cache = src.parent.name == "snapshots" and src.parent.parent.name.startswith("models--")
    linked = cache and file.is_symlink() and any(real.is_relative_to(root / "blobs") for root in (src.parents[1], src.parents[2]))
    if ((not linked and real != file) or not real.is_file() or real.stat().st_size != item.size):
        raise setup.SetupError(f"Choose a complete model folder. Missing or incompatible file: {item.rfilename}")
    out = dst / item.rfilename
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        raise setup.SetupError("Two model filenames conflict on this disk.")
    try:
        share._clone(str(real), str(out))
    except share.Unsupported:
        with real.open("rb") as source, out.open("xb") as dest:
            while block := source.read(4 * 1024 * 1024):
                if stop():
                    raise setup.Stopped("The set-up was stopped.") from None
                dest.write(block)
    if not weights.matches_file(out, item, stop):
        if stop():
            raise setup.Stopped("The set-up was stopped.")
        raise setup.SetupError(f"The selected model does not match {item.rfilename}. Check the model and revision.")


def install(plugin, workspace, folder, stop):
    """Check the chosen snapshot once against the Hub. Neither fetch missing model files nor modify the source."""
    chosen = target(plugin, workspace)
    if not chosen:
        raise setup.SetupError("Choose a supported model without an existing download.")
    w, dest = chosen
    src = Path(folder).expanduser()
    if not src.is_absolute() or not src.is_dir() or dest.resolve().is_relative_to(src.resolve()):
        raise setup.SetupError("Choose the absolute path of a separate model folder.")
    src = src.resolve()
    revision, files = _inventory(w)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".import-") as tmp:
        stage = Path(tmp) / "model"
        payload = stage / "snapshots" / revision if w.store == "cache" else stage
        for item in files.values():
            if stop():
                raise setup.Stopped("The set-up was stopped.")
            _copy(src, payload, item, stop)
        if missing := weights.missing_files(payload, w.only, w.skip):
            raise setup.SetupError(f"The selected model is missing {missing[0]}.")
        if w.store == "cache":
            (stage / "refs").mkdir()
            (stage / "refs/main").write_text(revision)
        else:
            weights.mark(stage, w, src, verified_revision=revision)
        if stop():
            raise setup.Stopped("The set-up was stopped.")
        if not target(plugin, workspace):
            raise setup.SetupError("The destination has changed. Refresh the model list.")
        stage.rename(dest)
        if w.store == "cache":
            record = models._record()
            record["done"] = sorted(set(record.get("done", [])) | {w.repo})
            models._save_record(record)
