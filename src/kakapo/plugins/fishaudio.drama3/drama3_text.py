"""The text Drama 3 is given for a line (adapter.py), kept free of the model so it can be tested anywhere.

Drama 3 reads its directions from the text itself (Fish Audio Drama 3 Technical Report, Appendix C, "Control syntax"):
a style prefix `[style] line` sets the delivery of the whole line, a point tag `[sighs]` puts a sound where it stands,
scoped tags `<whisper>...</whisper>` and speaker tokens `<|speaker:N|>` are markup too; text in round parentheses is
spoken. So the book's own square and angle brackets are made round (their words are still read), and the director's
words become the style prefix.
"""
import re

# the director's sound markers (director.SOUND_TAGS, VoxCPM2's own names) -> Drama 3 point tags (free words in its
# syntax; these are the report's and the cookbook's examples). Markers with no counterpart are left out.
POINT_TAGS = {"laughing": "laughs", "sigh": "sighs", "Uhm": "hesitates", "Shh": "shushes", "Surprise-wa": "gasps",
              "Surprise-yo": "gasps", "Dissatisfaction-hnn": "scoffs"}


def plain(text):
    """The line's own text with nothing Drama 3 would read as markup: [ ] and < > become round brackets."""
    s = " ".join(str(text).split())
    return s.translate(str.maketrans({"[": "(", "]": ")", "<": "(", ">": ")"}))


ENDS = "。！？!?…；;.~～—"
CLOSERS = "”’」』）)】》\"'"


def ended(text):
    """The text with a mark that ends it. A line cut before a speech ("……这时一个村民大喊", "……蹦起来了，") made Drama 3
    go on talking until its length limit, 47 s of babble after the words (2026-12-01: both such lines, seed 0); with a
    "。" both came out at their length on two seeds. A trailing comma or colon gives way to the end mark."""
    s = text.rstrip()
    core = s.rstrip(CLOSERS)
    if not re.sub(r"[\W_]", "", core) or core[-1] in ENDS:
        return s
    latin = len(re.findall(r"[A-Za-z]", core)) > len(re.findall(r"[⺀-鿿]", core))
    if core == s:
        s = s.rstrip(" ，,、：:；;")
    return s + ("." if latin else "。")


def compose(text, words=None, sound="none"):
    """The line as Drama 3 is given it: `[words] [point tag] text` (each part only when there is one), the text ended
    with a mark (ended)."""
    words = re.sub(r"[\[\]<>()（）]", "", " ".join(str(words or "").split())).strip(" ,，")
    tag = POINT_TAGS.get(sound)
    return " ".join(x for x in (f"[{words}]" if words else "", f"[{tag}]" if tag else "", ended(plain(text))) if x)


def whole_whisper(text, style, sound):
    """Only an explicit whole-line direction may wrap speech in a paired tag.

    Drama 3's splitter cannot cut inside that tag. Leave room for the speaker token in
    its 300-byte chunks. Longer passages keep the usual, splittable style prefix.
    """
    if style.casefold() not in {"whisper throughout", "全句耳语"}:
        return None
    line = ended(plain(text))
    if not worded(line):
        return None
    tag = POINT_TAGS.get(sound)
    spoken = (f"[{tag}] " if tag else "") + f"<whisper>{line}</whisper>"
    if len(spoken.encode("utf-8")) <= 280:
        return spoken
    return None


CUE = re.compile(r"\[[^\[\]]*\]|<\|[^|>]*\|>")  # a [bracketed] cue or a special token: markup, nothing to say


def too_long(text):
    """Seconds past which a take went on talking. Shared by the native and server adapters."""
    need = len(re.sub(r"[\W_]", "", CUE.sub("", text))) / 4.3  # audiobook pace, books.audio_minutes
    return max(3 * need, need + 8)


def worded(chunk):
    """Whether a chunk of the text has anything to say besides its cues."""
    return bool(re.sub(r"[\W_]", "", CUE.sub("", chunk)))


def cues_with_words(chunks):
    """The chunks a long text is generated in, with every cue in a chunk that has words.

    mlx-audio packs the text into chunks of about 300 bytes and never cuts a [cue]; when the direction and the sentence
    after it do not fit one chunk together (a first sentence of some 90 to 100 Chinese characters), the direction is made
    a chunk of its own: a text with nothing to say. Drama 3 then says the last words it was shown, the reference
    clip's, and the line follows without its direction. So a chunk without words is joined to the one after it (the
    last one: to the one before), a little over the size the packing aims at."""
    out, cues = [], []
    for c in chunks:
        if worded(c):
            out.append(" ".join(cues + [c]))
            cues = []
        else:
            cues.append(c)
    if cues:
        out = out[:-1] + [" ".join(out[-1:] + cues)]
    return out


def keep_cues_with_words(module):
    """Make a module's split_text (mlx-audio's Drama 3 model reads its own, by name, each time it generates) return its
    chunks as cues_with_words has them. False when the module has no split_text any more: nothing is changed then."""
    split = getattr(module, "split_text", None)
    if not callable(split):
        return False
    if not getattr(split, "cues_with_words", False):
        def split_text(text, *args, **kw):
            return cues_with_words(split(text, *args, **kw))

        split_text.cues_with_words = True
        module.split_text = split_text
    return True
