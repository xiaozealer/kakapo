"""Language codes and names, and the quotation marks a sentence may use."""

from __future__ import annotations

import re

LANGS = {  # code -> (English name, Chinese name, other names a sentence may use)
    "en": ("English", "英语", ("english", "英语", "英文")),
    "zh": ("Chinese", "中文", ("chinese", "mandarin", "中文", "汉语", "普通话", "国语", "华语")),
    "yue": ("Cantonese", "粤语", ("cantonese", "粤语", "广东话")),
    "ja": ("Japanese", "日语", ("japanese", "日语", "日文")),
    "ko": ("Korean", "韩语", ("korean", "韩语", "韩文")),
    "fr": ("French", "法语", ("french", "法语", "法文")),
    "de": ("German", "德语", ("german", "德语", "德文")),
    "es": ("Spanish", "西班牙语", ("spanish", "西班牙语", "西语")),
    "it": ("Italian", "意大利语", ("italian", "意大利语")),
    "pt": ("Portuguese", "葡萄牙语", ("portuguese", "葡萄牙语")),
    "ru": ("Russian", "俄语", ("russian", "俄语", "俄文")),
    "ar": ("Arabic", "阿拉伯语", ("arabic", "阿拉伯语")),
    "hi": ("Hindi", "印地语", ("hindi", "印地语")),
    "th": ("Thai", "泰语", ("thai", "泰语")),
    "vi": ("Vietnamese", "越南语", ("vietnamese", "越南语")),
    "id": ("Indonesian", "印尼语", ("indonesian", "印尼语")),
    "nl": ("Dutch", "荷兰语", ("dutch", "荷兰语")),
    "tr": ("Turkish", "土耳其语", ("turkish", "土耳其语")),
}

NAMES = [name for _, _, names in LANGS.values() for name in names]

QUOTES = r"\"([^\"]+)\"|“([^”]+)”|「([^」]+)」|『([^』]+)』|‘([^’]+)’|(?<![\w])'([^']+)'(?![\w])"

TARGET_PARAMS = ("to", "lang_to", "target")


def lang_code(value) -> str | None:
    """A language code from a code or a name in either language ("ja", "Japanese", "日语"); None when it is none of them."""
    v = str(value or "").strip().lower()
    if not v:
        return None
    if v in LANGS:
        return v
    for code, (_, _, names) in LANGS.items():
        if v in names or v.split("-")[0] == code:
            return code
    return None


def find_lang(text: str) -> str | None:
    """The first language named in a sentence."""
    t = text.lower()
    best = None
    for code, (_, _, names) in LANGS.items():
        for n in names:
            m = re.search(r"\b" + re.escape(n) + r"\b" if n.isascii() else re.escape(n), t)
            if m and (best is None or m.start() < best[0]):
                best = (m.start(), code)
    return best[1] if best else None
