"""The only places runtime libraries come from: PyPI for releases, and the GitHub repository each runtime names in
runtimes.toml for commits and for reading where an architecture is defined. Hosts, packages and repositories are fixed
by the catalogue, never by a request; responses are data and are never run.

Nothing here installs: runtime_manager compiles and installs a lock with uv against PYPI_INDEX only."""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request

PYPI_INDEX = "https://pypi.org/simple"
HOSTS = frozenset({"pypi.org", "api.github.com"})
MAX_BYTES = 8 * 2**20
COMMIT = re.compile(r"^[0-9a-f]{40}$")
RELEASE = re.compile(r"^\d+(?:\.\d+){0,3}$")  # final releases only: no pre, post, dev or local parts
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*$")


class SourceError(ValueError):
    """An allowlisted source could not be read or did not confirm what was asked."""


def allowed(url):
    """Whether a URL may be read: HTTPS on its default port to an allowlisted host, with no credentials in it."""
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    return (parts.scheme == "https" and parts.hostname in HOSTS and port in (None, 443)
            and parts.username is None and parts.password is None)


class _Redirects(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only to another allowed URL: HTTPS and an allowlisted host, the same rule as the first."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not allowed(newurl):
            raise SourceError("A runtime source redirected outside HTTPS on the allowed hosts.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _get(url, timeout=20):
    if not allowed(url):
        raise SourceError("Only PyPI and GitHub over HTTPS are runtime sources.")
    request = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "kakapo-runtimes"})
    opener = urllib.request.build_opener(_Redirects)
    try:
        with opener.open(request, timeout=timeout) as response:
            body = response.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise SourceError(f"The runtime source answered {exc.code}. Try again later.") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise SourceError("Cannot reach the runtime source. Installed versions keep working offline.") from None
    if len(body) > MAX_BYTES:
        raise SourceError("The runtime source sent too much data.")
    try:
        return json.loads(body)
    except ValueError:
        raise SourceError("The runtime source sent an unreadable answer.") from None


def _version_key(version):
    return tuple(int(p) for p in version.split("."))


class Sources:
    """Reads the allowlisted sources through `get(url) -> parsed JSON | None (not found)`; tests pass a stand-in."""

    def __init__(self, get=_get):
        self.get = get

    def latest_tag(self, repo):
        """Report upstream availability only. Executables still require a locally trusted manifest digest."""
        if not REPO.fullmatch(repo):
            raise SourceError("Unknown repository.")
        data = self.get(f"https://api.github.com/repos/{repo}/releases?per_page=30")
        versions = []
        for release in data if isinstance(data, list) else []:
            if not isinstance(release, dict) or release.get("draft") or release.get("prerelease"):
                continue
            tag = release.get("tag_name")
            if isinstance(tag, str) and RELEASE.fullmatch(tag.removeprefix("v")):
                versions.append(tag.removeprefix("v"))
        if not versions:
            raise SourceError("No stable release was found.")
        return max(versions, key=_version_key)

    def releases(self, package, limit=6):
        """The newest final releases of `package` on PyPI, newest first: version, upload time and the sha256 of each
        file. Yanked releases and releases without files are left out."""
        if not NAME.fullmatch(package):
            raise SourceError("Unknown package.")
        data = self.get(f"https://pypi.org/pypi/{package}/json")
        if not isinstance(data, dict) or not isinstance(data.get("releases"), dict):
            raise SourceError("PyPI did not list this package.")
        found = []
        for version, files in data["releases"].items():
            if not RELEASE.fullmatch(version) or not isinstance(files, list) or not files:
                continue
            if any(f.get("yanked") for f in files):
                continue
            digests = sorted({f.get("digests", {}).get("sha256", "") for f in files} - {""})
            if not digests or not all(re.fullmatch(r"[0-9a-f]{64}", d) for d in digests):
                continue
            uploaded = max((f.get("upload_time_iso_8601") or "" for f in files), default="")
            found.append({"version": version, "uploaded": uploaded, "sha256": digests})
        found.sort(key=lambda r: _version_key(r["version"]), reverse=True)
        return found[:limit]

    def release(self, package, version):
        """One final release, confirmed on PyPI, or SourceError."""
        if not RELEASE.fullmatch(version or ""):
            raise SourceError("Choose a final upstream release.")
        for item in self.releases(package, limit=1000):
            if item["version"] == version:
                return item
        raise SourceError(f"{package} {version} is not an available release on PyPI.")

    def commits(self, repo, limit=8):
        """The newest commits on the repository's default branch, for choosing one explicitly."""
        if not REPO.fullmatch(repo):
            raise SourceError("Unknown repository.")
        data = self.get(f"https://api.github.com/repos/{repo}/commits?per_page={int(limit)}")
        if not isinstance(data, list):
            raise SourceError("GitHub did not list the repository's commits.")
        out = []
        for item in data[:limit]:
            sha = item.get("sha", "") if isinstance(item, dict) else ""
            if COMMIT.fullmatch(sha):
                commit = item.get("commit") or {}
                out.append({"commit": sha, "date": ((commit.get("committer") or {}).get("date") or ""),
                            "title": (commit.get("message") or "").splitlines()[0][:120] if commit.get("message") else ""})
        return out

    def commit(self, repo, sha):
        """Confirm that `sha` is a full commit id of `repo`; returns its date and title."""
        if not REPO.fullmatch(repo):
            raise SourceError("Unknown repository.")
        if not COMMIT.fullmatch(sha or ""):
            raise SourceError("Enter the full 40-character commit id.")
        data = self.get(f"https://api.github.com/repos/{repo}/commits/{sha}")
        if not isinstance(data, dict) or data.get("sha") != sha:
            raise SourceError("This commit is not in the runtime's repository.")
        commit = data.get("commit") or {}
        return {"commit": sha, "date": (commit.get("committer") or {}).get("date") or "",
                "title": (commit.get("message") or "").splitlines()[0][:120] if commit.get("message") else ""}

    def defines(self, repo, path, refs):
        """Whether an upstream tree defines a file at `path` at the first of `refs` that exists: True, False, or None
        when no ref could be read. Only the listing is read; nothing is downloaded or run."""
        if not REPO.fullmatch(repo) or ".." in path or path.startswith("/"):
            raise SourceError("Unknown repository path.")
        quoted = urllib.parse.quote(path)
        for ref in refs:
            if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", ref):
                continue
            data = self.get(f"https://api.github.com/repos/{repo}/contents/{quoted}?ref={urllib.parse.quote(ref)}")
            if data is None:
                # The ref may not exist under this name; a missing file and a missing tag look the same here.
                tree = self.get(f"https://api.github.com/repos/{repo}/commits/{urllib.parse.quote(ref)}")
                if isinstance(tree, dict) and tree.get("sha"):
                    return False
                continue
            return isinstance(data, (dict, list))
        return None
