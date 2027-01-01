"""From plain text to a line list: split into narration and dialogue lines, give every line a speaker and a mood, and
cast the characters that have no voice of their own. Used by the studio (Split into lines) and by `kakapo speak`.

A line is {label, voice, text, mood}: `label` is the character in the text, `voice` the bank voice that speaks it. A
script's directions stay with it and are never read out: `stage_direction` is what stands before the line,
`stage_direction_after` what ends the text. `unsure` marks a line whose speaker the text leaves open.
"""
import re
from dataclasses import dataclass, replace

from kakapo import language, llm
from kakapo.casting import cast as casting
from kakapo.languages import PACKS
from kakapo.storage import read_json, write_json

MOODS = ["neutral", "happy", "angry", "sad", "melancholic", "surprised", "fearful", "disgusted"]  # melancholic: low, subdued (the model's 低落)
CHUNK = 50  # segments labelled per LLM call, each call with the preceding text as context
NARRATION_NAMES = {"narrator", "the narrator", "narration", "旁白", "叙述者", "敘述者", "叙述"}
UNNAMED = {"other", "unknown", "someone", "speaker", "character", "未知", "其他", "其他角色", "某人", "无名", "不明"}  # no name given
PRONOUNS = {"我", "俺", "咱", "你", "您", "他", "她", "它", "我们", "咱们", "你们", "他们", "她们",
            "i", "me", "you", "he", "him", "she", "her", "it", "we", "us", "they", "them"}


def spaced(text):
    """True for text whose spaces are part of it (any script but Chinese and Japanese), False for Chinese-style text: more
    words in other letters than Chinese characters or kana (a Chinese sentence with an English name in it stays Chinese)."""
    return len(re.findall(r"[^\W\d_\u2e80-\u9fff\uf900-\ufaff]+", text)) > len(re.findall(r"[\u2e80-\u9fff\uf900-\ufaff]", text))


def close_up(text):
    """Chinese-style text without the spaces and line ends its layout left in it. Those between two words of a script
    that is written with spaces are part of it ("他说Good morning, dear friend.") and stay, as one space."""
    cjk = re.compile(r"[\u2e80-\u9fff\uf900-\ufaff\uff00-\uffef]")

    def gap(m):
        a, b = text[:m.start()][-1:], text[m.end():m.end() + 1]
        return " " if a and b and not cjk.match(a) and not cjk.match(b) else ""
    return re.sub(r"\s+", gap, text)


def _first_person(text):
    return bool(re.search(r"\b(I|my|me)\b" if spaced(text) else "我", text))


ABBREVIATIONS = {"mr", "mrs", "ms", "dr", "prof", "st", "jr", "sr", "vs", "etc", "no", "mt", "capt", "col", "gen", "lt", "sgt", "e.g", "i.e"}
MAX_LINE = {False: 60, True: 220}  # characters a line may reach when short pieces are joined: Chinese text / text with spaces
JOIN_CONTEXT = 60  # characters a language pack sees on each side of a full stop: the whole text would be searched at every one
STOPS = ".!?…؟۔।॥։።"  # what ends a sentence in text with spaces


@dataclass(frozen=True)
class Rules:
    """What the splitter takes for granted about a text. RULES are the built-in ones; a book adds to them or changes them
    (Rules.of(its script_options)), and a text in a language of kakapo.languages adds that language's (for_text), so a
    language or a script's own habits need no change here."""
    narrators: frozenset = frozenset(NARRATION_NAMES)  # names that mean the narration
    unnamed: frozenset = frozenset(UNNAMED)  # names that name nobody
    pronouns: frozenset = frozenset(PRONOUNS)  # whoever speaks in this text, never a character of the bank
    abbreviations: frozenset = frozenset(ABBREVIATIONS)  # words whose full stop does not end a sentence
    first_person: tuple = ()  # words that show a text told in the first person, beside "I" and "我"
    quotes: tuple = ()  # pairs of marks that hold speech, beside the usual ones: (("‹", "›"),)
    moods: tuple = tuple(MOODS)  # the moods a line may be labelled with; none of them: left to the director
    script_lines: int = 2  # a text is a script when at least this many of its lines name a speaker,
    script_share: float = 0.75  # and this share of them
    line_length: tuple = (MAX_LINE[False], MAX_LINE[True])  # characters joined into one line: Chinese-style text / with spaces
    pack: object = None  # the language's module (kakapo.languages), set by for_language: not a book's option

    ADDED = ("narrators", "unnamed", "pronouns", "abbreviations")

    @classmethod
    def of(cls, given=None):
        """The rules with a book's script_options over them, checked: lists of words are added to the built-in ones, everything
        else replaces it. ValueError says what is wrong."""
        given, out = dict(given or {}), {}
        if unknown := set(given) - (set(cls.__dataclass_fields__) - {"pack"}):
            raise ValueError(f"unknown script options: {', '.join(sorted(unknown))}")
        for k, v in given.items():
            if k in (*cls.ADDED, "first_person", "moods"):
                if not isinstance(v, (list, tuple)) or len(v) > 200 or not all(isinstance(x, str) and x.strip() and len(x) <= 60 for x in v):
                    raise ValueError(f"{k} must be a list of words")
                words = [x.strip().lower() for x in v]
                if k == "moods" and set(words) - set(MOODS):
                    raise ValueError(f"moods must be among {', '.join(MOODS)}")
                out[k] = getattr(RULES, k) | {w.rstrip(".") if k == "abbreviations" else w for w in words} if k in cls.ADDED else tuple(dict.fromkeys(words))
            elif k == "quotes":
                if not isinstance(v, (list, tuple)) or len(v) > 20 or not all(
                        isinstance(x, (list, tuple)) and len(x) == 2 and all(isinstance(m, str) and len(m) == 1 and not m.isalnum() and not m.isspace() for m in x) for x in v):
                    raise ValueError("quotes must be a list of pairs of marks")
                out[k] = tuple(tuple(x) for x in v)
            elif k == "script_share":
                if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 < v <= 1:
                    raise ValueError("script_share must be above 0 and at most 1")
                out[k] = float(v)
            else:
                pair = k == "line_length"
                values = list(v) if pair and isinstance(v, (list, tuple)) else [v]
                low, high = (20, 1000) if pair else (1, 1000)
                if len(values) != (2 if pair else 1) or not all(type(x) is int and low <= x <= high for x in values):
                    raise ValueError(f"{k} must be {'two numbers' if pair else 'a number'} from {low} to {high}")
                out[k] = tuple(values) if pair else v
        return replace(RULES, **out)

    def for_language(self, code):
        """These rules with those of the language's pack added; unchanged for a language that has none."""
        pack = PACKS.get(code)
        if pack is None:
            return self
        return replace(self, pack=pack, abbreviations=self.abbreviations | pack.ABBREVIATIONS, pronouns=self.pronouns | pack.PRONOUNS,
                       first_person=tuple(dict.fromkeys((*self.first_person, *pack.FIRST_PERSON))))

    def for_text(self, text):
        """These rules for this text, with its language's when the language is clear."""
        return self.for_language(language.detect(text))

    def quoted(self):
        """The pattern of a speech in its marks."""
        more = [f"{re.escape(a)}(.+?){re.escape(b)}" for a, b in self.quotes]
        return re.compile("|".join([QUOTED.pattern, *more])) if more else QUOTED

    def tells_i(self, text):
        """Whether a stretch of narration is told in the first person."""
        return _first_person(text) or any(re.search(rf"\b{re.escape(w)}\b" if spaced(text) else re.escape(w), text, re.I) for w in self.first_person)


RULES = Rules()


def abbreviations(text, rules=RULES):
    """The abbreviations of a text, in any language: short words whose full stop is followed by a small letter somewhere
    in it ("Hr. von Berg", "ул. Ленина" beside "на ул. садовой"), beside the common English ones."""
    return rules.abbreviations | {m.group(1).lower() for m in re.finditer(r"(?<![\w.])(\w[\w.]{0,5})\.\s+(\w)", text) if m.group(2).islower()}


def begins(s, i):
    """True when a sentence can start at s[i]: a capital, a digit, or a letter of a script without capitals, after an
    opening mark or none."""
    if i < len(s) and s[i] in "\"“‘'«„([":
        i += 1
    c = s[i:i + 1]
    return c.isdigit() or c.isupper() or (c.isalpha() and c.lower() == c.upper())


def pieces_of(s):
    """A long stretch without any sentence end (Thai, verse) cut at its spaces into pieces of at most MAX_LINE."""
    if len(s) <= LONG_ASIDE[True] or any(c in STOPS for c in s):
        return [s]
    out = []
    for word in s.split(" "):
        if out and len(out[-1]) + len(word) < MAX_LINE[True]:
            out[-1] += " " + word
        else:
            out.append(word)
    return out


OPENS = {"（": "）", "(": ")", "【": "】", "〔": "〕", "《": "》", "“": "”", "‘": "’", "「": "」", "『": "』"}
CLOSES = set(OPENS.values())
ENDS = "。！？!?；"
LONG_ASIDE = {False: 100, True: 400}  # characters of a bracketed aside kept in one line (Chinese text / text with spaces)


def pairs(s):
    """{index of an opening bracket or quote mark: index of the mark that closes it}, for the marks that are closed; a
    stray one (a book's typo, or a quote that goes on into the next paragraph) is left out."""
    stack, out = [], {}
    for i, c in enumerate(s):
        if c in OPENS:
            stack.append(i)
        elif c in CLOSES:
            for k in range(len(stack) - 1, -1, -1):
                if OPENS[s[stack[k]]] == c:
                    out[stack[k]] = i
                    del stack[k:]
                    break
    return out


def sentences(s, with_spaces, short=ABBREVIATIONS, pack=None):
    """Cut a stretch of text after its sentence ends; the end marks, and the brackets or quote marks they close, stay with
    their sentence. A sentence end inside brackets or quote marks is not a cut: an aside in （…） stays in one line, so no
    line starts with "）" (seen 2026-12-02 in a book where a quarter of the asides hold a 。). An aside longer than
    LONG_ASIDE is cut at its sentence ends after all, each piece in its own brackets. short: words whose full stop does
    not end a sentence (abbreviations()). pack: the text's language module, which may tell of more such full stops."""
    match = pairs(s)
    long_ = LONG_ASIDE[with_spaces]
    if with_spaces:
        out, start, spans = [], 0, [(a, b) for a, b in match.items() if s[a] in "(“"]
        for m in re.finditer(rf"[{STOPS}]+[\"”’“»')\]]*\s+", s):
            if not begins(s, m.end()):
                continue
            word = re.search(r"([\w.]+)\.$", s[start:m.start() + 1])  # "Mr." or "J." before the space is not the end of a sentence
            if word and (word.group(1).lower() in short or len(word.group(1)) == 1):
                continue
            if word and pack and pack.joins(s[max(0, m.start() - JOIN_CONTEXT):m.start()], s[m.end():m.end() + JOIN_CONTEXT]):
                continue
            if any(a < m.start() < b and b - a <= long_ for a, b in spans):  # inside a short aside or quote
                continue
            out.append(s[start:m.end()].strip())
            start = m.end()
        return [q for p in out + [s[start:].strip()] if p for q in pieces_of(p)] or [s]
    out, start, prefix, open_, i = [], 0, "", [], 0
    while i < len(s):
        if i in match:
            open_.append(i)
        elif open_ and match[open_[-1]] == i:
            open_.pop()
        if s[i] not in ENDS:
            i += 1
            continue
        j = i + 1  # the end marks and the closing marks right after it belong to this sentence
        while j < len(s) and (s[j] in ENDS or s[j] in CLOSES):
            if open_ and match[open_[-1]] == j:
                open_.pop()
            j += 1
        if j < len(s) and s[j] in "，,、" and j > i + 1:  # "……说完了。），激动得……": the sentence goes on after the aside
            i = j
            continue
        if not open_:
            out.append(prefix + s[start:j])
            start, prefix = j, ""
        elif any(match[o] - o > long_ for o in open_):  # inside a long aside: cut, and close and reopen its brackets
            out.append(prefix + s[start:j] + "".join(OPENS[s[o]] for o in reversed(open_)))
            start, prefix = j, "".join(s[o] for o in open_)
        i = j
    if start < len(s):
        out.append(prefix + s[start:])
    return [p for p in out if p.strip()] or [s]


def speech_parts(q):
    """A quoted speech as ("quote", …) parts, with an aside in （…） or (…) inside it as narration of its own: a book's note
    in a speech (“挖着那行子了！（地方土语：行，读hang音……）”) is the author's, not the character's, so the narrator reads it
    and the director does not perform it."""
    asides = sorted((a, b) for a, b in pairs(q).items() if q[a] in "（(")
    out, pos = [], 0
    for a, b in asides:
        if a < pos:  # inside an aside already taken
            continue
        if q[pos:a].strip(" ，,、"):
            out.append(("quote", q[pos:a].lstrip(" ，,、")))
        out.append(("narr", q[a:b + 1]))
        pos = b + 1
        k = len(out) - 2  # a term's closing mark right after its note (‘七陔（……）’) goes back to the term
        while pos < len(q) and q[pos] in "’」』》〕】" and k >= 0 and out[k][0] == "quote":
            out[k] = ("quote", out[k][1] + q[pos])
            pos += 1
    if q[pos:].strip(" ，,、。.！!？?…"):
        out.append(("quote", q[pos:].lstrip(" ，,、")))
    elif out and out[-1][0] == "quote":  # the speech's last mark after the aside ("……（注）。") stays with the speech
        out[-1] = ("quote", out[-1][1] + q[pos:].strip())
    return out or [("quote", q)]


# a speech in its quotation marks: “…”, 「…」 and "…"; «…», „…“ and »…« of other languages. A comma is outside these last
# ones («Да», — сказал он), so a short one may still be speech: the labelling says whether it is.
QUOTED = re.compile(r"„(.+?)[“”\"]|«\s*(.+?)\s*»|»(.+?)«|[“「\"](.+?)[”」\"]")


def segments(text, rules=RULES):
    """Split into narration and quoted dialogue segments; without quotes, into sentences. Works for Chinese-style text
    (whitespace dropped, but between the words of another script in it: close_up) and for text written with spaces
    (whitespace kept, sentences end at . ! ?)."""
    en, rules = spaced(text), rules.for_text(text)
    text = re.sub(r"\s+", " ", text).strip() if en else close_up(text)
    short = abbreviations(text, rules) if en else rules.abbreviations
    # short quoted terms (“石门”, the so-called “smart” lock) are names/terms, not dialogue: keep them inside the line as ‘…’
    # (with spaces: a term never starts or ends with a space, which the words between two straight-quoted speeches do)
    term = r"[“\"]((?! )[^“”\".!?,;:…]{1,24}(?<! ))[”\"]" if en else r"[“\"]([^“”\"。！？!?，,]{1,8})[”\"]"
    text = re.sub(term, lambda m: f"‘{m.group(1)}’" if not en or len(m.group(1).split()) <= 2 else m.group(0), text)
    parts, pos = [], 0
    asides = [(a, b) for a, b in pairs(text).items() if text[a] in "（("]  # quote marks in an aside are the narration's, not a speech
    for m in rules.quoted().finditer(text):
        if any(a < m.start() < b for a, b in asides):
            continue
        if m.start() > pos:
            parts.append(("narr", text[pos:m.start()]))
        parts += speech_parts(m.group(m.lastindex))
        pos = m.end()
    if pos < len(text):
        parts.append(("narr", text[pos:]))
    out, glue = [], " " if en else ""
    for kind, s in parts:  # keep segments short enough for one line each
        first = len(out)  # short sentences are joined within one speech or one stretch of narration, never across two speeches
        for piece in sentences(s.strip(), en, short, rules.pack):
            if piece.strip("，,、 "):
                if len(out) > first and len(out[-1][1]) + len(piece) <= rules.line_length[en]:
                    out[-1] = (kind, out[-1][1] + glue + piece)
                else:
                    out.append((kind, piece.strip()))
    return out, any(k == "quote" for k, _ in out)


def told_by_i(segs, has_quotes, rules=RULES):
    """True when the text is told in the first person: its narration (outside the quotation marks) says "我" / "I" (or a word of
    the rules' first_person) at least twice. A text without quotation marks counts as one: its narration cannot be told from its speech.
    A kept recipe: it only decides whether the labelling prompt explains a narrator who speaks (a small model told
    so without need labelled plain narration as "我"); a caller that knows passes first_person itself."""
    if not has_quotes:
        return True
    return sum(rules.tells_i(s) for k, s in segs if k == "narr") >= 2


def label_segments(segs, has_quotes, cast, ctx="", alias=None, first_person=None, notes="", decided=None, reader=None, rules=RULES):
    """LLM: a (speaker, mood) per segment, or (speaker, mood, "unsure") where the text leaves the speaker open.
    cast: the bank's character voices; alias: learned name -> character. notes: what the user asked of the whole book,
    shown only so that it can say who is who. decided: {segment: speaker} settled before, when only the others are asked.
    first_person: whether the text is told in the first person (None: judged from these segments, told_by_i). Only then
    is the LLM told what to do with a narrator who speaks, and offered a character called "我": told both in a
    third-person chapter, it named a character "我" for saying "我" in his own speech."""
    if first_person is None:
        first_person = told_by_i(segs, has_quotes, rules)
    if not first_person:  # no character is called "我" in a story told in the third person
        cast = [c for c in cast if c.lower() not in rules.pronouns]
    codes = {"N": "NARRATOR", **{f"C{i + 1}": c for i, c in enumerate(cast)}, "O": "OTHER"}
    # with quotation marks only the quoted segments can be dialogue: the LLM sees every segment for context but
    # labels only the quotes (less output, and narration about a character is never given that character's voice)
    ask = [i for i, (k, _) in enumerate(segs) if k == "quote"] if has_quotes else list(range(len(segs)))
    if decided is not None:
        ask = [i for i in ask if i not in decided]
    if not ask:
        return [("NARRATOR", "auto")] * len(segs)
    said = lambda i: f"({decided[i]}) " if decided and i in decided and decided[i] != "NARRATOR" else ""
    # The speaker needs to distinguish a name in a stage direction from someone
    # being addressed in dialogue. Restore quotes only in the model's input.
    numbered = "\n".join(f"[{i}] {said(i)}“{s}”" if has_quotes and k == "quote" else f"[{i}] {said(i)}{s}" for i, (k, s) in enumerate(segs))
    if spaced(numbered):  # the same request in English for text written in English and the like
        prompt = ("Below is a story passage cut into numbered segments" + (" (narration, or dialogue that was in quotation marks)" if has_quotes else "") + ". "
                  + ("Label only the dialogue: " + ", ".join(map(str, ask)) + ". " if has_quotes else "Label every segment. ")
                  + "For each give name (who speaks: \"narrator\" for narration, else the character's name or what they are called), speaker (their code) "
                  + ("mood (to read it in) " if rules.moods else "") + "and sure (\"no\" when the text leaves open who speaks).\nCodes: N=narrator (narration, including tags such as \"he said\"), "
                  + ", ".join(f"{k}={v}" for k, v in codes.items() if k not in ("N", "O")) + (", " if len(codes) > 2 else "") + "O=anyone not listed. "
                  + ("In a first-person story what \"I\" says in quotation marks is not narration: speaker O, name \"I\" or the narrator's name when "
                     "the text gives it (a listed code only when \"I\" is that character)." if first_person else "") + "\n"
                  + (f"mood: {', '.join(rules.moods)}. " if rules.moods else "") + "Output JSON only.\n\n"
                  + (f"[The producer's notes on the book: use them only to tell who is who]\n{notes}\n\n" if notes else "")
                  + ("A name in brackets says who speaks a segment, already settled.\n" if decided else "")
                  + (f"[Earlier text] {ctx}\n" if ctx else "") + "[Passage]\n" + numbered)
    else:
        prompt = ("下面是小说的编号片段" + ("（旁白或引号内的对白）" if has_quotes else "") + "。"
                  + ("只标注这些对白：" + "、".join(map(str, ask)) + "。" if has_quotes else "请标注每个片段。")
                  + "每个填 name（说话人：旁白填“旁白”，角色填名字或称呼）、speaker（代码）" + ("、mood（朗读情绪）" if rules.moods else "") + "和 sure（原文看不出是谁说的填 no，否则 yes）。\n"
                  + "代码：N=旁白（含“某某说道：”这类提示语），" + "，".join(f"{k}={v}" for k, v in codes.items() if k not in ("N", "O"))
                  + "，O=名单外的角色。"
                  # the text may be any book, so nothing about the source audiobook's narrator is assumed: a first-person
                  # narrator who speaks is a character like any other and gets a voice by casting
                  + ("第一人称叙述时，“我”在引号内说的话不是旁白：speaker 用 O，name 填“我”或文中“我”的名字（“我”就是名单中某角色时才用其代码）。" if first_person else "") + "\n"
                  + (f"mood：{', '.join(rules.moods)}。" if rules.moods else "") + "只输出JSON。\n\n"
                  + (f"【制作人对全书的说明，只用来判断谁是谁】\n{notes}\n\n" if notes else "")
                  + ("括号里的名字是已经确定的说话人。\n" if decided else "")
                  + (f"【前文】{ctx}\n" if ctx else "") + "【正文】\n" + numbered)
    # name before speaker: the model writes who speaks, then picks the code. With the code first it must commit to a code
    # before naming anyone; measured on another book's chapter (19 quoted lines with clear attributions), code-first was
    # right on 6-17 of 19 depending on the build (Q4/Q6/Q8 gave a new character's 12 lines to a bank voice), name-first
    # on 16-19 of 19 for every build tried (GGUF Q4/Q5/Q6/Q8, MLX 5- and 6-bit)
    item = llm.obj({"name": {"type": "string"}, "speaker": {"type": "string", "enum": list(codes)}, **({"mood": {"type": "string", "enum": list(rules.moods)}} if rules.moods else {}),
                    "sure": {"type": "string", "enum": ["yes", "no"]}})
    res = (reader or llm.ask)(prompt, llm.obj({str(i): item for i in ask}), max_tokens=60 + 48 * len(ask))
    out = []
    for i, (k, _) in enumerate(segs):
        if str(i) not in res:
            out.append(("NARRATOR", "auto"))
            continue
        r = {"mood": "auto", **res[str(i)]}  # (no moods to choose from: the director decides)
        lab = codes[r["speaker"]]
        if k == "narr" and lab == "OTHER":
            lab = "NARRATOR"
        if lab == "OTHER":  # a character outside the cast: keep its name (mapped through the learned aliases when known)
            nm = " ".join(r["name"].split()) if spaced(r["name"]) else "".join(r["name"].split())  # "Mary 王" == "Mary王", but "Mr Lee" keeps its space
            code = codes.get(nm.upper())
            if code or nm.lower() in rules.unnamed:  # a code written as the name ("O", "C2"), or no name: not a character called "O"
                lab = code if code not in (None, "NARRATOR") else "OTHER"  # (narration was settled above)
                out.append((lab, r["mood"]))
                continue
            # a pronoun means whoever speaks in *this* text: the source audiobook's alias for it (its own "我") does not apply
            lab = (nm if nm.lower() in rules.pronouns else (alias or {}).get(nm, nm)) or "OTHER"
            if nm.lower() in rules.narrators:  # the LLM named the narration itself as a speaker
                lab = "NARRATOR"
        out.append((lab, r["mood"]) + (("unsure",) if r.get("sure") == "no" and lab != "NARRATOR" else ()))
    return out


# a script's speech: "Name: what they say" (or 名字：说的话) on a line of its own; the name is short and has no quote marks.
# How it is said may stand in brackets after the name: "Name (whispering): what they say"
SPEECH_RE = re.compile(r"^\s*([^\s:：\"“”「」()（）\[\]【】][^:：\"“”「」()（）\[\]【】.!?。！？]{0,23}?)\s*(?:[(（\[【][^()（）\[\]【】]{1,120}[)）\]】]\s*)?[:：]\s*(\S.*?)\s*$")
MANNER_RE = re.compile(r"^[^:：()（）\[\]【】]*[(（\[【]([^()（）\[\]【】]{1,120})[)）\]】]\s*[:：]")
DIRECTION_RE = re.compile(r"^\s*[\[(（【].*[\])）】]\s*$")  # a whole line in brackets, "[Music fades in]": for the ear, not spoken
CUES = " / "  # between the directions that stand before one line


def script_rows(text, force=False, rules=RULES):
    """A text written as a script -> ([(name, speech, direction)], the direction that ends it); None when it is not one
    (script_lines). force: the user says it is one, whatever share of its lines name a speaker."""
    rows, waiting, n = [], [], 0
    for r in str(text or "").splitlines():
        if not r.strip():
            continue
        if DIRECTION_RE.match(r):
            waiting.append(re.sub(r"^\s*[\[(（【]\s*|\s*[\])）】]\s*$", "", r).strip())
            continue
        m, how = SPEECH_RE.match(r), MANNER_RE.match(r)
        n += bool(m)
        if m and how:
            waiting.append(how.group(1).strip())
        name, speech = (m.group(1).strip(), m.group(2)) if m else ("NARRATOR", r.strip())
        rows.append((name, speech, CUES.join(w for w in waiting if w)))
        waiting = []
    if not rows or not force and (n < rules.script_lines or n < rules.script_share * len(rows)):
        return None
    return rows, CUES.join(w for w in waiting if w)


def script_lines(text):
    """A text written as a script, one speech per line as "Name: what they say" -> [(name, speech)], in order; None when
    it is not one (fewer than two such lines, or under three quarters of its lines that are not directions). A direction
    (a whole line in brackets) is left out (script_rows has them); any other line is the narrator's."""
    found = script_rows(text)
    return [(name, speech) for name, speech, _ in found[0]] if found else None


def script_split(rows, bank_voices, narrator="NARRATOR", rules=RULES):
    """A script's speeches (script_lines, or script_rows with their directions) -> lines: the speaker is the name written
    before each speech (a narration name, "Narrator" or 旁白, is the narrator), a long speech is cut at its sentence ends
    like any text, the mood is left to the director ("auto"). A direction goes with the first line after it, as
    `stage_direction`. No LLM is needed: the script says who speaks."""
    cast, lines = [v for v in bank_voices if v not in ("NARRATOR", narrator)], []
    short = abbreviations(" ".join(row[1] for row in rows), rules)
    for name, speech, *cue in rows:
        label = "NARRATOR" if name.lower() in rules.narrators else name
        en = spaced(speech)
        speech = re.sub(r"\s+", " ", speech).strip() if en else close_up(speech)
        pieces = []
        for piece in sentences(speech, en, short, rules.pack):
            if pieces and len(pieces[-1]) + len(piece) <= rules.line_length[en]:
                pieces[-1] += (" " if en else "") + piece
            else:
                pieces.append(piece.strip())
        made = [{"label": label, "voice": label if label in cast else narrator or "", "text": p, "mood": "auto"} for p in pieces]
        if made and cue and cue[0]:
            made[0]["stage_direction"] = cue[0]
        lines += made
    return lines


def one_voice(text, narrator, *, script=None, directions="cue", rules=None):
    """Text -> (lines, "one_voice"): the usual segments, every one of them the narrator's and spoken by `narrator`. No
    language model is asked and no character is named, whatever the text's quotation marks or written names say. A script
    is still read as one, so that its speakers' names are not read aloud."""
    lines, method = split_text(text, [narrator], use_llm=False, narrator=narrator, script=script, directions=directions, rules=rules)
    for line in lines:
        line.update(label="NARRATOR", voice=narrator)
        line.pop("unsure", None)  # who speaks was not asked, so nothing is left open
    return lines, "one_voice" if lines else method


def settle(segs, labels, has_quotes, offered, alias, first_person, notes, log=print, **options):
    """Ask once more who speaks the segments left open, a passage at a time, now with the speakers settled around them
    (the first time several passages were asked at once, none knowing the answers of another). Returns the labels; what
    stays open stays "unsure"."""
    labels = list(labels)
    waiting = [i for i, x in enumerate(labels) if len(x) > 2 or x[0] == "OTHER"]
    while waiting:
        a = max(0, waiting[0] - 8)
        here = [i for i in waiting if i < a + CHUNK]
        waiting = waiting[len(here):]
        b = min(len(segs), here[-1] + 5)
        decided = {i - a: labels[i][0] for i in range(a, b) if i not in here}
        try:
            got = label_segments(segs[a:b], has_quotes, offered, alias=alias, first_person=first_person, notes=notes, decided=decided, **options)
        except Exception as ex:
            log(f"split: could not ask again about {len(here)} unclear speakers ({ex})")
            return labels
        for i in here:
            if len(got[i - a]) == 2 and got[i - a][0] != "OTHER" and (got[i - a][0] != "NARRATOR" or segs[i][0] == "narr"):
                labels[i] = got[i - a]
    return labels


def split_text(text, bank_voices, use_llm=True, alias=None, log=print, narrator="NARRATOR", known=(), partial=None, on_chunk=None, strict=False, before="", *, ensure_llm=None,
               script=None, directions="cue", brief="", reader=None, parallel=None, rules=None):
    """Text -> (lines, method). method: "llm", "rules" (LLM unavailable or failed: every quote is an unknown speaker) or "none".
    narrator: the bank voice that reads narration (VoiceBank.narrator(); "" for an empty bank). Narration lines keep the
    label NARRATOR whatever that voice is called.
    For a book's chapters (books.py): known: characters of earlier chapters, offered to the LLM by name so a character
    keeps the same name from chapter to chapter; partial: the [label, mood] of the segments already labelled by a split
    that stopped (whole passages); on_chunk(labels so far, number of segments) after every passage; strict: an LLM failure
    is raised instead of falling back to rules; before: the text just before this one (the end of the previous chapter),
    shown to the LLM as the earlier text of the first passage: a chapter that opens in the middle of a conversation has
    no speech tags of its own to say who is talking.
    A text written as a script ("Name: what they say", script_lines) is split by its names instead, method "script".
    script: True or False when the user says whether it is one (None: told by its lines). directions: "cue" keeps a
    script's directions with its lines (stage_direction), "ignore" drops them. brief: what the user asked of the whole
    book, which may say who is who. rules: Rules, or a book's script_options for Rules.of.
    Studio supplies ensure_llm to reserve memory and load its model only when there are passages to label."""
    if directions not in ("cue", "ignore"):
        raise ValueError('directions must be "cue" or "ignore"')
    rules = (rules if isinstance(rules, Rules) else Rules.of(rules)).for_text(text)
    found = script_rows(text, force=bool(script), rules=rules) if script is not False else None
    if script and found is None and text.strip():  # said to be a script: its directions are never read aloud instead
        raise ValueError("This script has only stage directions. Add a line for someone to say.")
    if found is not None:
        rows, last = found
        lines = script_split(rows, bank_voices, narrator, rules)
        if last and lines:
            lines[-1]["stage_direction_after"] = last
        if directions == "ignore":
            for line in lines:
                line.pop("stage_direction", None)
                line.pop("stage_direction_after", None)
        return lines, "script"
    segs, has_quotes = segments(text, rules)
    if not segs:
        return [], "none"
    cast = [v for v in bank_voices if v not in ("NARRATOR", narrator)]
    offered = cast + [k for k in known if k not in cast and k not in ("NARRATOR", "OTHER", narrator)]
    labels, method = [("NARRATOR" if k == "narr" else "OTHER", "auto") for k, _ in segs], "rules"
    if use_llm:
        try:
            found = [tuple(x) for x in (partial or [])]
            if len(found) != len(segs):  # a stopped split: keep its whole passages, label the rest
                found = found[:len(found) // CHUNK * CHUNK]
            starts, gap = list(range(len(found), len(segs), CHUNK)), " " if spaced(text) else ""

            if starts and ensure_llm is not None and not ensure_llm():
                raise RuntimeError(f"the LLM is not available ({llm.why_not()}): press Resume when it is")

            earlier = segments(before, rules)[0][-8:] if before.strip() else []  # as much as a later passage sees of the text before it
            first_person = told_by_i(segs, has_quotes, rules)  # judged on the whole text: one passage can be all dialogue

            options = {**({"reader": reader} if reader else {}), **({"rules": rules} if rules != RULES else {})}

            def passage(c):
                return label_segments(segs[c:c + CHUNK], has_quotes, offered, gap.join(s for _, s in (segs[max(0, c - 8):c] if c else earlier)), alias, first_person,
                                      **({"notes": brief} if brief else {}), **options)

            # a passage is asked with the text before it, not with the answers before it: several are asked at once
            # (llm.together) and taken in order, so what is saved after each is still a run of whole passages
            workers = {"workers": parallel} if parallel else {}
            for got, c in zip(llm.together(passage, starts, **workers), starts):
                found += got
                log(f"split: {min(c + CHUNK, len(segs))}/{len(segs)} segments")
                if on_chunk:
                    on_chunk([list(x) for x in found], len(segs))
            labels, method = settle(segs, found, has_quotes, offered, alias, first_person, brief, log, **options), "llm"
        except Exception as ex:
            if strict:
                raise
            log(f"LLM split failed, using rules: {ex}")
    lines = [{"label": lab, "voice": lab if lab in cast else narrator or "",  # unknown characters start with the narration voice until they are cast
              "text": s, "mood": mood, **({"unsure": True} if open_ or lab == "OTHER" else {})} for (_, s), (lab, mood, *open_) in zip(segs, labels)]
    return lines, method


def read_cards(paths):
    """The voice cards of the bank (clone/bank/voice_cards.json) and of voices uploaded in the studio
    (studio/custom/voice_cards.json), in one dict; a later file wins."""
    cards = {}
    for p in [paths] if isinstance(paths, str) else paths:
        cards.update(read_json(p, {}))
    return cards


def cast_unknown(lines, bank_voices, cards_path, map_path, use_llm=True, log=print, narrator="NARRATOR", pool=None, recast=False, only=None, have=None,
                 book=None, fit=None, requests=None, wishes=None, opts=None, reader=None, parallel=None):
    """Give the characters without a bank voice a voice (in place). Saved choices are reused; new characters are cast by
    the LLM when it is available. cards_path: one voice-card file or a list of them (read_cards); only voices that have a
    card and are in the bank can be chosen, and never the narration voice (narrator).
    pool: the voices casting may choose from (None: all of them); a saved choice outside it is cast again.
    recast: cast every character again, ignoring the saved choices (manual ones included).
    only: the characters to cast (None: every character without a bank voice); the lines of the others are left alone.
    have: {character: voice} already decided (a book's characters, the voices the page's lines have). Given, it stands
    in for the bank's saved choices, which are then not read: the characters to cast are all asked, and the others'
    voices count as speaking in this text. map_path: where new choices are saved (None: nowhere, as for a book, whose
    own characters keep them). book: the book being cast (a voice designed for another book is never chosen; one designed
    for no book, such as an extra, may be). fit: the fit rules' arguments for casting.cast (rules, design, evidence, counts,
    reserved). wishes, opts: how the user wants characters to sound and to be cast, and
    reader, parallel: the chat model to ask (casting.cast). requests: a dict that gets the characters no voice fits ({character: {design: "main" | "extra", profile, note}}).
    Returns ({character: {voice, reason, note}}, [characters still without a voice])."""
    unknown = sorted({l["label"] for l in lines if (l["label"] not in bank_voices or l["label"] == narrator) and l["label"] not in ("NARRATOR", "OTHER")
                      and (only is None or l["label"] in only)})
    info = {}
    if not unknown:
        return info, []
    saved = read_json(map_path, {}) if map_path else {}
    known = dict(saved) if have is None else {c: {"voice": v} for c, v in have.items() if v and c not in unknown}
    cards = {v: c for v, c in read_cards(cards_path).items() if v in bank_voices and v != narrator and (pool is None or v in pool)
             and (c.get("designed") or {}).get("book") in (None, book)}  # a designed voice belongs to its own book
    redo = {c for c in unknown if recast or (pool is not None and c in known and known[c].get("voice") not in pool)}
    if use_llm and cards and any(c not in known or c in redo for c in unknown):
        try:
            asked = {k: v for k, v in (("wishes", wishes), ("opts", opts), ("reader", reader), ("parallel", parallel)) if v}
            got = casting.cast(lines, cards, {c: m for c, m in known.items() if c not in redo}, log=log, only=unknown, **(fit or {}), **asked)
            if requests is not None:
                requests.update({c: m for c, m in got.items() if m.get("design")})
            got = {c: m for c, m in got.items() if m.get("voice")}
            known.update(got)
            if map_path:
                saved.update(got)
                write_json(map_path, saved)
        except Exception as ex:
            log(f"casting failed: {ex}")
    for l in lines:
        m = known.get(l["label"])
        if m and m["voice"] in bank_voices and l["label"] in unknown and (pool is None or m["voice"] in pool):
            l["voice"] = m["voice"]
            info[l["label"]] = {"voice": m["voice"], "reason": m.get("reason", ""), "note": m.get("note", ""), **({"uncertain": m["uncertain"]} if m.get("uncertain") else {})}
    return info, [c for c in unknown if c not in info]
