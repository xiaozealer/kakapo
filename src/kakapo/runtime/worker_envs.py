"""Independently installable audio worker environments from the same locks as model setup."""
import shutil
from dataclasses import dataclass
from pathlib import Path

from kakapo import config, models, portable
from kakapo.runtime import runtime_manager, runtime_plugins, setup

NAMES = {"speech": "IndexTTS", "voxcpm": "VoxCPM / ASR", "edit": "Dots TTS Edit", "separate": "Mel-Band RoFormer",
         "pipeline": "Director / Paraformer / Emotion"}


@dataclass(frozen=True)
class Environment:
    key: str
    folder: Path
    version: str

    def installed(self):
        return models.env_ready(self.key) and models.package_ready(self.key)

    def check(self):
        # Only manage paths derived from Studio's own configuration. Never purge an interpreter override.
        if environments().get("worker." + self.key) != self:
            raise ValueError("Worker location changed. Refresh Runtimes first.")
        if self.folder.exists() and not (self.folder / "pyvenv.cfg").is_file():
            raise ValueError("This folder is not a Studio Python environment.")
        if runtime_plugins.in_use(self.folder):
            raise ValueError("A model is using this environment. Stop it first.")

    def install(self, stopped, say, progress):
        with setup.making_lock(self.folder):
            self.check()
            existing = self.folder.exists()
            progress("install")
            try:
                for cmd in models.env_commands(self.key):
                    if stopped():
                        raise runtime_manager.Stopped()
                    setup.run_command(cmd, should_stop=stopped, log=say)
                progress("verify")
                if not self.installed():
                    raise ValueError("The worker is missing required packages.")
            except BaseException as exc:
                if not existing and self.folder.is_dir() and not self.folder.is_symlink():
                    shutil.rmtree(self.folder)
                if isinstance(exc, setup.Stopped):
                    raise runtime_manager.Stopped() from None
                raise
        return {"version": self.version, "label": self.version}

    def remove(self):
        with setup.making_lock(self.folder):
            self.check()
            if not self.folder.exists():
                raise ValueError("This worker is no longer installed.")
            shutil.rmtree(self.folder)


def environments():
    root = config.workspace() / "work" / "runtimes"
    if portable.is_link(root) or portable.is_link(root.parent):
        return {}
    found = {}
    for name, (version, python, lock, _) in models.envs().items():
        if name not in NAMES or not lock.is_file():
            continue
        folder = root / f"{name}-{config.backend()}-py{version.replace('.', '')}"
        if portable.is_link(folder) or Path(python()) != portable.env_python(folder):
            continue
        found["worker." + name] = Environment(name, folder, "Python " + version)
    return found
