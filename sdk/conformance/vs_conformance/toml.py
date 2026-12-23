"""Reading plugin.toml: `tomllib` (Python 3.11+), else `tomli` if installed, else a small reader of the TOML a manifest uses.

The small reader knows tables, arrays of tables, dotted keys, basic and literal strings (also triple-quoted), integers,
floats, booleans, arrays and inline tables. It does not know dates and times, which a manifest has no use for.
"""
from __future__ import annotations

import re

_BARE = re.compile(r"[A-Za-z0-9_-]+")
_NUMBER = re.compile(r"[+-]?(?:0x[0-9A-Fa-f_]+|0o[0-7_]+|0b[01_]+|(?:\d[\d_]*)(?:\.\d[\d_]*)?(?:[eE][+-]?\d+)?|inf|nan)")
_ESCAPES = {"b": "\b", "t": "\t", "n": "\n", "f": "\f", "r": "\r", '"': '"', "\\": "\\"}


class TOMLError(ValueError):
    pass


def loads(text: str) -> dict:
    try:
        import tomllib

        return tomllib.loads(text)
    except ModuleNotFoundError:
        pass
    try:
        import tomli

        return tomli.loads(text)
    except ModuleNotFoundError:
        pass
    return parse(text)


def parse(text: str) -> dict:
    """The small reader alone (tests compare it with tomllib)."""
    return _Reader(text).document()


class _Reader:
    def __init__(self, s: str):
        self.s, self.i = s.replace("\r\n", "\n"), 0

    def fail(self, what):
        line = self.s.count("\n", 0, self.i) + 1
        raise TOMLError(f"line {line}: {what}")

    def peek(self, n=1):
        return self.s[self.i : self.i + n]

    def spaces(self):
        while self.peek() in (" ", "\t"):
            self.i += 1

    def blank(self):  # spaces, newlines and comments
        while self.i < len(self.s):
            c = self.peek()
            if c in " \t\n":
                self.i += 1
            elif c == "#":
                while self.i < len(self.s) and self.peek() != "\n":
                    self.i += 1
            else:
                break

    def end_of_line(self):
        self.spaces()
        if self.peek() == "#":
            while self.i < len(self.s) and self.peek() != "\n":
                self.i += 1
        if self.i < len(self.s):
            if self.peek() != "\n":
                self.fail(f"unexpected {self.peek()!r}")
            self.i += 1

    def expect(self, tok):
        if not self.s.startswith(tok, self.i):
            self.fail(f"expected {tok!r}")
        self.i += len(tok)

    def document(self) -> dict:
        root: dict = {}
        cur = root
        while True:
            self.blank()
            if self.i >= len(self.s):
                return root
            if self.s.startswith("[[", self.i):
                self.i += 2
                keys = self.keys()
                self.expect("]]")
                parent = self.walk(root, keys[:-1])
                arr = parent.setdefault(keys[-1], [])
                if not isinstance(arr, list):
                    self.fail(f"{keys[-1]} is not an array of tables")
                cur = {}
                arr.append(cur)
            elif self.peek() == "[":
                self.i += 1
                keys = self.keys()
                self.expect("]")
                cur = self.walk(root, keys)
            else:
                keys = self.keys()
                self.expect("=")
                self.spaces()
                self.put(cur, keys, self.value())
            self.end_of_line()

    def walk(self, t: dict, keys: list) -> dict:
        for k in keys:
            v = t.setdefault(k, {})
            if isinstance(v, list):
                v = v[-1]
            if not isinstance(v, dict):
                self.fail(f"{k} is not a table")
            t = v
        return t

    def put(self, t: dict, keys: list, value):
        t = self.walk(t, keys[:-1])
        if keys[-1] in t:
            self.fail(f"{keys[-1]} is given twice")
        t[keys[-1]] = value

    def keys(self) -> list:
        out = []
        while True:
            self.spaces()
            c = self.peek()
            if c in ('"', "'"):
                out.append(self.string())
            else:
                m = _BARE.match(self.s, self.i)
                if not m:
                    self.fail("expected a key")
                out.append(m.group())
                self.i = m.end()
            self.spaces()
            if self.peek() == ".":
                self.i += 1
                continue
            return out

    def value(self):
        c = self.peek()
        if c in ('"', "'"):
            return self.string()
        if c == "[":
            self.i += 1
            items = []
            while True:
                self.blank()
                if self.peek() == "]":
                    self.i += 1
                    return items
                items.append(self.value())
                self.blank()
                if self.peek() == ",":
                    self.i += 1
                elif self.peek() != "]":
                    self.fail("expected , or ] in an array")
        if c == "{":
            self.i += 1
            t: dict = {}
            self.spaces()
            if self.peek() == "}":
                self.i += 1
                return t
            while True:
                keys = self.keys()
                self.expect("=")
                self.spaces()
                self.put(t, keys, self.value())
                self.spaces()
                if self.peek() == ",":
                    self.i += 1
                elif self.peek() == "}":
                    self.i += 1
                    return t
                else:
                    self.fail("expected , or } in an inline table")
        for word, val in (("true", True), ("false", False)):
            if self.s.startswith(word, self.i):
                self.i += len(word)
                return val
        m = _NUMBER.match(self.s, self.i)
        if not m or not m.group():
            self.fail("expected a value")
        self.i = m.end()
        tok = m.group().replace("_", "")
        if tok.lstrip("+-").startswith(("0x", "0o", "0b")):
            sign = -1 if tok.startswith("-") else 1
            body = tok.lstrip("+-")
            return sign * int(body[2:], {"x": 16, "o": 8, "b": 2}[body[1]])
        if any(ch in tok for ch in ".eE") or tok.lstrip("+-") in ("inf", "nan"):
            return float(tok)
        return int(tok)

    def string(self) -> str:
        q = self.peek()
        if self.s.startswith(q * 3, self.i):
            self.i += 3
            if self.peek() == "\n":
                self.i += 1
            end = self.s.find(q * 3, self.i)
            if end < 0:
                self.fail("unterminated string")
            while self.s.startswith(q, end + 3):  # up to two quotes may end the content
                end += 1
            raw, self.i = self.s[self.i : end], end + 3
            return raw if q == "'" else self.unescape(raw, multiline=True)
        self.i += 1
        if q == "'":
            end = self.s.find("'", self.i)
            if end < 0 or "\n" in self.s[self.i : end]:
                self.fail("unterminated string")
            raw, self.i = self.s[self.i : end], end + 1
            return raw
        out, s = [], self.s
        while True:
            if self.i >= len(s) or s[self.i] == "\n":
                self.fail("unterminated string")
            c = s[self.i]
            if c == '"':
                self.i += 1
                return "".join(out)
            if c == "\\":
                out.append(self.escape())
            else:
                out.append(c)
                self.i += 1

    def escape(self) -> str:
        e = self.s[self.i + 1 : self.i + 2]
        if e in _ESCAPES:
            self.i += 2
            return _ESCAPES[e]
        if e in ("u", "U"):
            n = 4 if e == "u" else 8
            hexd = self.s[self.i + 2 : self.i + 2 + n]
            self.i += 2 + n
            return chr(int(hexd, 16))
        self.fail(f"unknown escape \\{e}")

    def unescape(self, raw: str, multiline: bool) -> str:
        out, i = [], 0
        while i < len(raw):
            c = raw[i]
            if c == "\\" and multiline and re.match(r"\\[ \t]*\n", raw[i:]):  # line-ending backslash: trim to next text
                i += 1
                while i < len(raw) and raw[i] in " \t\n":
                    i += 1
                continue
            if c == "\\":
                sub = _Reader(raw)
                sub.i = i
                out.append(sub.escape())
                i = sub.i
                continue
            out.append(c)
            i += 1
        return "".join(out)
