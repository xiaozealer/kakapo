"""The Studio and command-line tools share one settings document per workspace."""
from contextlib import contextmanager
from pathlib import Path

from kakapo.storage import locked_update, read_json, write_json


class WorkspaceSettings:
    """Merge only the requested preferences. Leave other tools' keys untouched."""

    def __init__(self, workspace):
        self.path = Path(workspace) / "studio" / "custom" / "settings.json"

    def read(self) -> dict:
        """A fresh snapshot. Missing preferences are normal, damaged preferences are not."""
        saved = read_json(self.path, {})
        if not isinstance(saved, dict):
            raise ValueError(f"Expected a settings object in {self.path}")
        return saved

    @contextmanager
    def edit(self):
        """Read and edit the latest preferences atomically. Exceptions leave the document untouched."""
        with locked_update(self.path):
            saved = self.read()
            yield saved
            write_json(self.path, saved)

    def update(self, **changes):
        if changes:
            with self.edit() as saved:
                saved.update(changes)

    def choose_step(self, step, plugin_id):
        """An empty plugin restores that step's default, keeping all other choices."""
        with self.edit() as saved:
            choices = saved.setdefault("steps", {})
            if not isinstance(choices, dict):
                raise ValueError(f"Expected a step mapping in {self.path}")
            if plugin_id:
                choices[step] = plugin_id
            else:
                choices.pop(step, None)
