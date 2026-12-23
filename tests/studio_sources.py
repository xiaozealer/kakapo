"""Source for the Vue surfaces that share the Python editor's DOM and translations."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "frontend" / "src"


def frontend(*files):
    paths = [ROOT / name for name in files] if files else sorted(
        path for path in ROOT.rglob("*") if path.suffix in {".ts", ".vue"}
    )
    return "\n".join(path.read_text(encoding="utf-8") for path in paths)


def function(js, name):
    """The text of a top-level function of the script, from its declaration to the next top-level line."""
    m = re.search(r"^(?:async )?function " + re.escape(name) + r"\(.*?(?=^(?:async function |function |const |let |\$\(|\[\"|// ---- ))",
                  js, re.S | re.M)
    if not m:
        raise AssertionError(f"no function {name}")
    return m.group(0)
