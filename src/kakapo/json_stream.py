"""The string value of one top-level field of a JSON object, decoded while the object is still being written.

A model answering to a schema writes JSON such as {"answer": "Here is a calmer version …"}. Only the declared field is
prose a person may read as it arrives: keys, other fields, nested objects and the quotes around the value are not.

    reader = FieldReader("answer")
    for chunk in chunks:            # any split, even inside an escape or a multi-byte character's escape
        show(reader.feed(chunk))    # the decoded characters of answer's value that are now certain

What it yields, joined, is a prefix of json.loads(text)[field] and equals it once the closing quote has arrived. Text
before the first "{" (a fence, a preamble) is skipped. A field with the same name inside a nested object or array is
ignored. When the text stops looking like that object, or the field's value is not a string, nothing more is yielded.
"""
from __future__ import annotations

import json

_WS = " \t\r\n"
_HEX = "0123456789abcdefABCDEF"


def _settled(raw):
    """How much of a JSON string body can be decoded now: never half an escape, never a high surrogate whose low half
    may still follow."""
    i = safe = 0
    n = len(raw)
    while i < n:
        if raw[i] != "\\":
            i += 1
            safe = i
            continue
        if i + 1 >= n:
            break
        if raw[i + 1] != "u":
            i += 2
            safe = i
            continue
        if i + 6 > n:
            break
        unit = raw[i + 2:i + 6]
        if not all(c in _HEX for c in unit):  # invalid; let the decoder reject it
            return n
        if 0xD800 <= int(unit, 16) <= 0xDBFF:
            tail = raw[i + 6:i + 12]
            pattern = ("\\", "u", "dD", "cdefCDEF", _HEX, _HEX)
            if all(c in allowed for c, allowed in zip(tail, pattern)):
                if len(tail) < 6:
                    break  # the low surrogate may still be arriving
                i += 12
                safe = i
                continue
        i += 6
        safe = i
    return safe


class FieldReader:
    """Feed text in any pieces; get back the decoded characters of one top-level string field."""

    def __init__(self, field):
        self.field = field
        self.done = False  # the value ended, or the text is not the expected object
        self.complete = False  # the closing quote of the field's value arrived
        self._state = "pre"
        self._key = ""
        self._raw = ""
        self._escape = False
        self._depth = 0

    def feed(self, text):
        if self.done or not text:
            return ""
        out = []
        for c in text:
            if self._step(c, out):
                break
        if self._state == "field" and not self.done:
            out.append(self._decode(_settled(self._raw)))
        return "".join(out)

    def _decode(self, end):
        """Decode raw[:end] exactly as json.loads would, and keep the rest."""
        if not end:
            return ""
        piece, self._raw = self._raw[:end], self._raw[end:]
        try:
            return json.loads('"' + piece + '"')
        except ValueError:  # a raw control character or a bad escape: json.loads would refuse the whole answer
            self.done = True
            return ""

    def _stop(self):
        self.done = True
        return True

    def _step(self, c, out):  # noqa: C901 - one small state machine
        state = self._state
        if state == "pre":
            if c == "{":
                self._state = "key"
        elif state == "key":  # inside the top-level object, between members
            if c == '"':
                self._state, self._key, self._escape = "keystr", "", False
            elif c == "}":
                return self._stop()
            elif c not in _WS and c != ",":
                return self._stop()
        elif state == "keystr":
            if self._escape:
                self._escape = False
                self._key += c
            elif c == "\\":
                self._escape = True
                self._key += c
            elif c == '"':
                try:
                    self._key = json.loads('"' + self._key + '"')
                except ValueError:
                    return self._stop()
                self._state = "colon"
            else:
                self._key += c
        elif state == "colon":
            if c == ":":
                self._state = "value"
            elif c not in _WS:
                return self._stop()
        elif state == "value":
            if c in _WS:
                return False
            if self._key == self.field:
                if c != '"':
                    return self._stop()  # not a string: nothing to show
                self._state, self._raw, self._escape = "field", "", False
            elif c == '"':
                self._state, self._depth, self._escape = "skipstr", 0, False
            elif c in "{[":
                self._state, self._depth = "skip", 1
            else:
                self._state = "scalar"
        elif state == "skipstr":
            if self._escape:
                self._escape = False
            elif c == "\\":
                self._escape = True
            elif c == '"':
                self._state = "skip" if self._depth else "key"
        elif state == "skip":
            if c == '"':
                self._state, self._escape = "skipstr", False
            elif c in "{[":
                self._depth += 1
            elif c in "}]":
                self._depth -= 1
                if not self._depth:
                    self._state = "key"
        elif state == "scalar":
            if c == ",":
                self._state = "key"
            elif c == "}":
                return self._stop()
        elif state == "field":
            if self._escape:
                self._escape = False
            elif c == "\\":
                self._escape = True
            elif c == '"':
                out.append(self._decode(len(self._raw)))
                if not self.done:
                    self.complete = True
                return self._stop()
            self._raw += c
        return False
