"""The Python distribution ships Studio with no Node runtime or remote assets."""

import re
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest

from kakapo.studio import page


def test_all_editor_fragments_are_included_once():
    names = page._INCLUDE.findall(page.PAGE.read_text(encoding="utf-8"))
    files = (page.PAGE.parent / "editor").iterdir()
    assert sorted(names) == sorted(f.name for f in files if f.suffix in {".css", ".js", ".html"})
    assert "<!-- include:" not in page.read_page()


def test_studio_assets_are_bundled_on_the_studio_origin():
    html = page.studio_html()
    assets = re.findall(r'(?:src|href)="(/next/assets/[^"]+)"', html)
    for ext in (".css", ".js"):
        assert any(url.endswith(ext) for url in assets)
    for url in assets:
        assert (page.WEB / url.removeprefix("/next/")).is_file()
    assert (page.WEB / "licenses.txt").is_file()


def test_missing_or_incomplete_bundle_reports_an_installation_error():
    with tempfile.TemporaryDirectory() as empty, patch.object(page, "WEB", Path(empty)):
        with pytest.raises(page.MissingBundle, match="missing"):
            page.studio_html()
        (page.WEB / "index.html").write_text('<head><script src="/next/assets/gone.js"></script></head>')
        with pytest.raises(page.MissingBundle, match="incomplete"):
            page.studio_html()
