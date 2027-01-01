"""A small GitHub API client for workflows that hold a write token. Standard library only.

What it cannot read completely raises, so a check that uses it stays closed."""
import json
import time
import urllib.error
import urllib.request


class GitHubError(Exception):
    """The state could not be read completely."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # a redirect would take the token along
        return None


class GitHub:
    def __init__(self, url: str, token: str):
        self.url, self.token = url.rstrip("/"), token
        self.open = urllib.request.build_opener(NoRedirect).open

    def call(self, method: str, path: str, body=None):
        request = urllib.request.Request(self.url + path, method=method, data=json.dumps(body).encode() if body is not None else None, headers={
            "Authorization": "Bearer " + self.token, "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json", "User-Agent": "kakapo-checks"})
        for attempt in range(4):
            try:
                with self.open(request, timeout=20) as answer:
                    return json.load(answer)
            except urllib.error.HTTPError as e:
                if e.code not in (429, 500, 502, 503, 504) or attempt == 3:
                    raise GitHubError(f"{method} {path}: HTTP {e.code}") from None
            except (OSError, ValueError) as e:
                if attempt == 3:
                    raise GitHubError(f"{method} {path}: {type(e).__name__}") from None
            time.sleep(2 ** attempt)

    def get(self, path: str):
        return self.call("GET", path)

    def post(self, path: str, body):
        return self.call("POST", path, body)


def pages(api, path: str) -> list:
    found = []
    for page in range(1, 51):
        part = api.get(f"{path}{'&' if '?' in path else '?'}per_page=100&page={page}")
        if not isinstance(part, list):
            raise GitHubError(f"{path}: not a list")
        found += part
        if len(part) < 100:
            return found
    raise GitHubError(f"{path}: too long to read")


def fingerprint(pull: dict) -> tuple:
    return (pull["state"], pull["head"]["sha"], pull["base"]["ref"], pull["base"]["sha"], pull["commits"], pull["changed_files"], (pull.get("user") or {}).get("id"))
