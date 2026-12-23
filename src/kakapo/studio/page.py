"""Assemble Studio's shared editor in script order, including in an offline install."""

import re
from pathlib import Path

from starlette.staticfiles import StaticFiles

PAGE = Path(__file__).with_name("index.html")
WEB = PAGE.with_name("web")
_INCLUDE = re.compile(r"^<!-- include: ([a-z0-9-]+\.(?:js|css|html)) -->\n", re.MULTILINE)


def read_page() -> str:
    """Only the checked-in template names files. Never expand content supplied by a workspace."""
    def include(match):
        return (PAGE.parent / "editor" / match[1]).read_text(encoding="utf-8")

    return _INCLUDE.sub(include, PAGE.read_text(encoding="utf-8"))


class HashedAssets(StaticFiles):
    """The frontend bundle's files: each name carries a hash of its content, so a browser keeps them without asking again."""

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response


class MissingBundle(RuntimeError):
    """The installed package or checkout is missing a required frontend artifact."""


def studio_html() -> str:
    try:
        assets = (WEB / "index.html").read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise MissingBundle("Studio is missing its frontend. Reinstall Kakapo or build the frontend.") from exc
    head = assets.partition("<head>")[2].partition("</head>")[0]
    urls = re.findall(r'(?:src|href)="(/next/assets/[^"]+)"', head)
    if not any(url.endswith(".js") for url in urls) or not all((WEB / url.removeprefix("/next/")).is_file() for url in urls):
        raise MissingBundle("Studio assets are incomplete. Reinstall Kakapo or rebuild the frontend.")
    return read_page().replace("<!-- studio-assets -->", head, 1)
