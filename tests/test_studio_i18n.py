"""The studio page's two languages: every interface string has English (its key) and Simplified Chinese, and no Chinese is
left in the page outside the translation table. Checks the assembled page and Vue sources."""

import json
import re
import unittest
from html.parser import HTMLParser

from kakapo.studio.page import read_page
from tests.studio_sources import frontend

TABLE = re.compile(r'<script type="application/json" id="i18n">(.*?)</script>', re.S)
GLOSSARY = re.compile(r"<!-- i18n glossary.*?-->", re.S)
CJK = re.compile(r"[⺀-⿿　-〿぀-ヿ㄀-ㇿ㐀-䶿一-鿿豈-﫿＀-￯]")
LIT = r'"((?:[^"\\\n]|\\.)*)"'  # a JS string literal in double quotes (the page writes every key that way)
# t() calls whose key is not written out: the translation layer itself, and keys marked with N_() where they are stored
DYNAMIC = {"key, p", "n === 1 ? one : many, {...p, n}", "m", "key, g.map((x, k) => k ? srvPart(x) : x)", "el._i18n", "el._i18nh", "el[k]",
           "tk.note", "q_[1]", "lab", "c.error, {err: c.errArg}"}


def js_string(lit):
    return json.loads('"' + lit + '"')


def call_args(src, start):
    """The text inside the parentheses that open at src[start] (string literals may hold parentheses)."""
    depth, i, quote = 0, start, None
    while i < len(src):
        c = src[i]
        if quote:
            if c == "\\":
                i += 1
            elif c == quote:
                quote = None
        elif c in "\"'`":
            quote = c
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return src[start + 1:i]
        i += 1
    raise ValueError(f"unbalanced call at {start}")


class Marked(HTMLParser):
    """Keys of the static markup: data-i18n (the element's first own text), data-i18n-html (its markup as written),
    data-i18n-title / -placeholder / -aria (that attribute's value)."""

    VOID = {"input", "br", "hr", "img", "meta", "link", "use", "source"}

    def __init__(self, src):
        super().__init__(convert_charrefs=True)
        self.src, self.lines = src, [0] + [m.end() for m in re.finditer("\n", src)]
        self.keys, self.stack = [], []

    def pos(self):
        line, col = self.getpos()
        return self.lines[line - 1] + col

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        for flag, attr in (("data-i18n-title", "title"), ("data-i18n-placeholder", "placeholder"), ("data-i18n-aria", "aria-label")):
            if flag in a:
                self.keys.append((attr, a.get(attr) or ""))
        if tag in self.VOID:
            return
        start = self.pos() + len(self.get_starttag_text())
        self.stack.append({"tag": tag, "text": "data-i18n" in a, "html": "data-i18n-html" in a, "start": start, "got": False})

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in self.VOID:
            self.stack.pop()

    def handle_data(self, data):
        if self.stack and self.stack[-1]["text"] and not self.stack[-1]["got"] and data.strip():
            self.stack[-1]["got"] = True
            self.keys.append(("text", data.strip()))

    def handle_endtag(self, tag):
        while self.stack:
            el = self.stack.pop()
            if el["html"]:
                self.keys.append(("html", self.src[el["start"]:self.pos()].strip()))
            if el["text"] and not el["got"]:
                self.keys.append(("text", ""))
            if el["tag"] == tag:
                break


def page():
    return read_page()


def table(src):
    return json.loads(TABLE.search(src).group(1))


def used_keys(src):
    """{key: where} for every key the page uses."""
    keys, body = {}, TABLE.sub("", src)
    script = body[body.index("<script>"):]
    for m in re.finditer(r"(?<![\w.$])t\(", script):
        if script[max(0, m.start() - 9):m.start()] == "function ":
            continue
        args = call_args(script, m.end() - 1)
        lit = re.match(LIT + r"\s*(,|$)", args.strip())
        if lit:
            keys[js_string(lit.group(1))] = "t()"
        elif args.strip() not in DYNAMIC:
            keys["\0dynamic t(" + args.strip()[:60] + ")"] = "a t() call whose key is not a literal"
    for m in re.finditer(r"(?<![\w.$])tn\(", script):
        lits = re.findall(LIT, call_args(script, m.end() - 1))
        if len(lits) < 2:
            if "(n, one, many, p)" not in script[m.start():m.start() + 30]:
                keys["\0tn without two literals"] = "tn()"
            continue
        keys[js_string(lits[0])] = keys[js_string(lits[1])] = "tn()"
    for m in re.finditer(r"(?<![\w.$])N_\(" + LIT + r"\)", script):
        keys[js_string(m.group(1))] = "N_()"
    for m in re.finditer(r"(?<![\w.$])srv\(" + LIT + r",\s*" + LIT + r"\)", script):
        keys[js_string(m.group(2))] = "srv()"
    server = re.search(r"const SERVER_TEXT = new Set\(\[(.*?)\]\);", script, re.S).group(1)
    for lit in re.findall(LIT, server):
        keys[js_string(lit)] = "SERVER_TEXT"
    parser = Marked(src)
    parser.feed(body[:body.index("<script>")])
    for kind, k in parser.keys:
        keys[k] = "data-i18n " + kind
    vue = frontend().replace("\\'", "'")
    # Shared labels include ternaries, plural forms and arguments passed through helpers.
    for key in table(src)["zh"]:
        if repr(key) in vue or json.dumps(key, ensure_ascii=False) in vue:
            keys[key] = "Vue"
    for match in re.finditer(r"""\btr\(\s*(['"])(.*?)\1\s*[,)]""", vue):
        keys[match[2]] = "tr()"
    return keys


class StudioLanguages(unittest.TestCase):
    def setUp(self):
        self.src = page()
        self.tab = table(self.src)

    def test_every_key_has_both_languages(self):
        zh, keys = self.tab["zh"], used_keys(self.src)
        self.assertGreater(len(keys), 500)
        bad = [k for k in keys if k.startswith("\0")]
        self.assertEqual(bad, [], "keys that cannot be checked")
        missing = sorted(k for k in keys if not k.strip() or not str(zh.get(k, "")).strip())
        self.assertEqual(missing, [], "keys with no Chinese")

    def test_no_unused_translations(self):
        unused = sorted(set(self.tab["zh"]) - set(used_keys(self.src)))
        self.assertEqual(unused, [])

    def test_placeholders_match(self):
        for k, v in self.tab["zh"].items():
            self.assertEqual(sorted(re.findall(r"\{\w+\}", k)), sorted(re.findall(r"\{\w+\}", v)), k)

    def test_chinese_has_no_english_left(self):  # model and product names, units, tags and placeholders excepted
        names = [r'<sub targ="new">old</sub>', "<ins>new</ins>", "<del>old</del>", "VoxCPM2", "Drama 3", "Breeze TTS 2", "BreezeBlue", "Whisper", "IndexTTS", r"dots\.tts\.edit", "dots",
                 "Hugging Face", "OpenAI", "AI Kakapo", "LLM", "MP3", "WAV", "EPUB", "PDF", "DOCX", "TXT", "FB2", "MOBI", "AZW3?",
                 "KFX", "DRM", "OCR", "Kindle", "Calibre", "Markdown", "HTML", "RTF", "DOC", "ODT", "zip", "mobi", "Print Replica",
                 r"META-INF/container\.xml", "poppler", "pdftotext", "brew install", "uv", r"scripts/install\.sh", r"https?://\S*",
                 r"KAKAPO_\w+", "work/venv-dots", "Python", "GPU", "Mac", "GB", "MB", "KB", "dB", "Hz", "Euler", "Midpoint", "RK4", "Esc", "Shift",
                 "num_steps", "v_edit", "v_plain", "ins", "red", "random", r"\.pdf", "CC BY-NC", "MERaLiON", "MIT", r"plugin\.toml",
                 "Qwen3-ASR", "Paraformer-zh", "Ubuntu", "Debian", r"CAM\+\+", "UTMOS22"]
        allowed = re.compile(r"(?<![A-Za-z])(?:" + "|".join(names) + r")(?![A-Za-z])")
        for k, v in self.tab["zh"].items():
            words = re.findall(r"[A-Za-z]{2,}", re.sub(r"<[^>]*>|\{\w+\}", " ", allowed.sub("", v)))
            self.assertEqual(words, [], f"{k!r} -> {v!r}")

    def test_no_chinese_outside_the_table(self):
        rest = GLOSSARY.sub("", TABLE.sub("", self.src))
        found = [(rest.count("\n", 0, m.start()) + 1, rest[max(0, m.start() - 30):m.end() + 10]) for m in CJK.finditer(rest)]
        self.assertEqual(found, [])

    def test_table_shape(self):
        self.assertEqual(set(self.tab["languages"]), {"en", "zh"})
        self.assertTrue(GLOSSARY.search(self.src), "the glossary comment next to the table")


if __name__ == "__main__":
    unittest.main()


class NoShadowedTranslation(unittest.TestCase):
    def test_no_function_hides_t_and_then_calls_it(self):
        """A local `t` (a take, a token, a target) hides the translation function t(): a later t("...") in the same
        function then throws "t is not a function" (it did in edUse)."""
        lines = read_page().split("\n")
        top = re.compile(r"^(async )?function |^document\.|^\$\(|^addEventListener|^const |^let |^// ")
        local = re.compile(r"\b(?:const|let|var)\s+(?:[\w$]+\s*=\s*[^;]*?,\s*)*t\s*=|function\s+\w+\((?:[^)]*,\s*)?t\s*[,)]")
        bad = []
        for i, line in enumerate(lines):
            if not local.search(line) or re.search(r"for\s*\(\s*let\s+t\b", line):  # a loop's own t ends with the loop
                continue
            j = i + 1
            while j < len(lines) and not top.match(lines[j]):
                j += 1
            calls = [k + 1 for k in range(i, j) if re.search(r"(?<![\w.$])t\([\"'`]", lines[k])]
            if calls:
                bad.append(f"line {i + 1} declares t, line {calls[0]} calls t()")
        self.assertEqual(bad, [])
