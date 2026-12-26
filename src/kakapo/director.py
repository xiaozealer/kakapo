"""The director: for each line of new text, decide from the surrounding story how it should be spoken, then pick the narrator's own
real clip that was delivered that way in the most similar situation. That clip becomes the line's delivery clip (IndexTTS 2.0 copies
mood and pace from it; the timbre still comes from the voice's fixed clip).

1. Direction (one LLM call per passage): the LLM reads the lines before and after and writes a sheet per line: mood, and pace / pitch /
   loudness as low / normal / high *relative to that voice's usual* (the same scale `kakapo delivery` measured on the real clips).
   The prompt shows real performances of each voice (context, line, measured delivery) so the LLM directs in this narrator's style.
2. Shortlist (no LLM): the voice's clips whose measured delivery is closest to the sheet.
3. Choice (one LLM call per line): the LLM sees each shortlisted clip's own story context and picks the most similar situation.
Nothing is preset per book: levels are terciles of each voice's own clips, examples and candidates come from the input audiobook.

Modes (how a direction reaches the speech model):
- "clips": steps 1-3; the line copies its delivery clip (as above). For voices with many measured clips.
- "words" (VoxCPM2, Drama 3): one LLM call per passage of up to eight lines (direct_words): for each line a short
  description of how it is said, in the form VoxCPM2 is trained on (two to four comma-separated phrases in the line's
  language, the feeling first, no pauses or stressed words), or "none"; following how the feeling moves through the
  passage. Narration gets words only when the telling has a mood, lightly. Given to the model in brackets before the
  line (Drama 3: its style prefix, Fish Audio Drama 3 Technical Report, Appendix C). A sound at the start of the line,
  from the markers the model can make (sounds_for: Drama 3 has point tags for some). No clip, no network.
  Checked on Drama 3 (2026-11-30, two seeds): whisper, loud and high pitch are followed strongly in English and Chinese
  words, slow and low pitch moderately, "very fast" barely; Chinese words for a Chinese line work as well as English.
- "mood" (a model that takes no words and copies no clip, but takes a mood by name): one LLM call per passage (direct_moods)
  for each line's mood and how strong it is, a second mood where the model mixes them. In mode "clips" a line whose voice
  has no clip to copy takes its sheet's mood the same way, when the caller says the model takes one (facts).
A model with none of these controls is not directed: its lines are made as they are (services/speak.facts `direct`).
(Three earlier modes were removed on 2026-11-13: "settings" and "auto", which applied the sheet as the model's own
mood, speed, pitch and loudness settings, and "manner", the first composed delivery from six answers. They are in the
repository's history. "manner2", a manner word for a retrained IndexTTS 2.0 network, was removed on 2026-11-15:
delivery is now set by editing the generated line with dots.tts.edit.)
Usage: kakapo direct deliverables/chapter_lines.json --pick 22-28,55-59 --name chapter
Writes deliverables/<name>_director.json: {line number: {sheet, delivery_id, reason, shortlist}}.
"""
import argparse
import json
import os
import re
import time
import unicodedata
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from kakapo import config, llm

MOODS = ["neutral", "happy", "angry", "sad", "melancholic", "surprised", "fearful", "disgusted"]
MOOD_ZH = {"neutral": "平静", "happy": "高兴", "angry": "愤怒", "sad": "悲伤", "melancholic": "低落", "surprised": "惊讶", "fearful": "害怕", "disgusted": "厌恶"}
LV = ["low", "normal", "high"]
WORD = {"rate": {"low": "语速慢", "normal": "语速正常", "high": "语速快"}, "f0": {"low": "音调低", "normal": "音调正常", "high": "音调高"},
        "loud": {"low": "音量小", "normal": "音量正常", "high": "音量大"}}
name = lambda v: "旁白" if v == "NARRATOR" else v
level = {"type": "string", "enum": LV}
STRENGTHS = ["light", "medium", "strong"]
MIXES = ["none", "some", "half"]  # how much of the second mood: none, a touch, as much as the first
HOLDS = ["none", "long", "very long"]  # the last syllable as spoken, drawn out, drawn out a lot
PHRASE = llm.obj({"text": {"type": "string"}, "pitch": {"type": "integer"}, "volume": {"type": "integer"}, "pace": {"type": "integer"},
                  "hold": {"type": "string", "enum": HOLDS}})
# pitch: % above (+) or below (-) the voice's usual pitch; volume: dB louder or quieter than its usual level (as BatonVoice's
# planner moves its values relative to the speaker's baseline); phrases: the line cut where its delivery changes
SHEET = llm.obj({"mood": {"type": "string", "enum": MOODS}, "mood2": {"type": "string", "enum": MOODS}, "mix": {"type": "string", "enum": MIXES},
                 "strength": {"type": "string", "enum": STRENGTHS}, "rate": level, "pitch": {"type": "integer"}, "volume": {"type": "integer"},
                 "hold": {"type": "string", "enum": HOLDS}, "phrases": {"type": "array", "maxItems": 4, "items": PHRASE}, "why": {"type": "string"}})
PLAIN = {"mood": "neutral", "mood2": "neutral", "mix": "none", "strength": "light", "rate": "normal", "pitch": 0, "volume": 0, "hold": "none", "phrases": [],
         "f0": "normal", "loud": "normal", "why": "no direction: the voice's usual delivery"}
PITCH_RANGE, VOLUME_RANGE = (-40, 100), (-12, 12)  # what a sheet may ask for
PACE_RANGE = (40, 160)  # a phrase's pace, % of the line's
HOLD = {"none": 1.0, "long": 2.0, "very long": 3.5}  # times the last syllable's steady sound is held
MOOD_MIX = {"none": 0.0, "some": 0.3, "half": 0.5}  # the second mood's share of the strength (the speech model mixes its emotions by weight)
MODES = ("clips", "words", "mood")
# how strongly a mood is asked for (speak/1 mood intensity): medium is the engine's own default (tts/engine.MOOD_STRENGTH);
# the other two have not been judged by ear
MOOD_LEVELS = {"light": 0.4, "medium": 0.7, "strong": 0.9}


# ---- the whole story, read once before directing: who is who and where the story goes, so a passage is not directed blind
STORY = llm.obj({"summary": {"type": "string"}, "tone": {"type": "string"},
                 "characters": {"type": "array", "maxItems": 8, "items": llm.obj({"name": {"type": "string"}, "about": {"type": "string"}})}})
STORY_CHUNK = 12000  # characters read in one request; a longer text is read in parts and their summaries are joined
# kept short: the answer is the slowest part of this request, and the background is sent again with every passage
STORY_ASK = ("summary：按顺序写主要情节和情绪走向（哪里紧张、轻松、悲伤、激烈），不超过150字；tone：整体基调，不超过20字；"
             "characters：主要人物（不含旁白，最多8个），name 用文中称呼，about 写身份、性格和说话方式，不超过25字。只输出JSON。")


def summarize(L, log=print):
    """What the director should know before directing any passage: the story's course and emotional arc (at most about 150
    characters), its overall tone, and the main characters with how they speak (about 25 characters each). That adds a few
    hundred tokens to each passage's prompt, against the 8 lines before and 3 after it sees otherwise.
    L: [{label, voice, text}]. Returns {summary, tone, characters: [{name, about}]}, or None when the LLM fails."""
    text = "\n".join(f"{name(l.get('label') or l['voice'])}：{l['text']}" for l in L)
    if not text.strip():
        return None
    try:
        parts = [text[i:i + STORY_CHUNK] for i in range(0, len(text), STORY_CHUNK)]
        read = [llm.ask("下面是有声书的文本" + (f"（全文第{k + 1}/{len(parts)}部分）" if len(parts) > 1 else "")
                        + "，每行为“说话人：内容”。请为配音导演写出背景。\n"
                        + STORY_ASK + "\n\n【文本】\n" + part, STORY, max_tokens=1200) for k, part in enumerate(parts)]
        if len(read) == 1:
            return read[0] if story_text(read[0]) else None
        joined = "\n\n".join(f"【第{k + 1}部分】\n{story_text(r)}" for k, r in enumerate(read))
        merged = llm.ask("下面是有声书按顺序各部分的梗概、基调和人物。请合并成全文的背景，供配音导演使用。\n"
                         + STORY_ASK + "\n\n" + joined, STORY, max_tokens=1200)
        return merged if story_text(merged) else None
    except Exception as ex:  # directing goes on without it
        log(f"director: could not summarise the text ({ex}); directing from the nearby lines only")
        return None


def story_text(st):
    """The story context as it appears in a prompt ("" for none or for an answer of the wrong shape)."""
    if not isinstance(st, dict) or not isinstance(st.get("summary"), str):
        return ""
    chars = "\n".join(f"- {c.get('name', '')}：{c.get('about', '')}" for c in st.get("characters") or [] if isinstance(c, dict))
    notes = ("\n【本书的表演笔记】\n" + st["direction_notes"]) if st.get("direction_notes") else ""
    return f"【故事梗概】{st.get('summary', '')}\n【整体基调】{st.get('tone', '')}" + (f"\n【人物】\n{chars}" if chars else "") + notes


def clamp(x, lo_hi):
    try:
        return int(max(lo_hi[0], min(lo_hi[1], round(float(x)))))
    except (TypeError, ValueError):
        return 0


def tidy(sheet, text):
    """A sheet as the LLM wrote it -> checked: pitch and volume within range, the f0 and loud levels the clip search uses
    derived from them, and phrases kept only when they are 2-4 pieces that put together give the line's text."""
    sh = dict(PLAIN, **(sheet or {}))
    sh["pitch"], sh["volume"] = clamp(sh.get("pitch"), PITCH_RANGE), clamp(sh.get("volume"), VOLUME_RANGE)
    sh["f0"] = "high" if sh["pitch"] >= 15 else "low" if sh["pitch"] <= -10 else "normal"
    sh["loud"] = "high" if sh["volume"] >= 3 else "low" if sh["volume"] <= -3 else "normal"
    sh["hold"] = sh.get("hold") if sh.get("hold") in HOLD else "none"
    ph = [{"text": str(p.get("text", "")), "pitch": clamp(p.get("pitch"), PITCH_RANGE), "volume": clamp(p.get("volume"), VOLUME_RANGE),
           "pace": clamp(p.get("pace") or 100, PACE_RANGE) or 100, "hold": p.get("hold") if p.get("hold") in HOLD else "none"}
          for p in sh.get("phrases") or [] if isinstance(p, dict)]
    squash = lambda t: "".join(str(t).split())
    sh["phrases"] = ph if 2 <= len(ph) <= 4 and all(squash(p["text"]) for p in ph) and squash("".join(p["text"] for p in ph)) == squash(text) else []
    return sh


def moods_of(sheet):
    """(mood, second mood or None, the second's share, strength factor) of a sheet. The weights asked of the model are
    strength x [(1 - share) of the first mood + share of the second], and neutral asks for nothing: so "neutral with some
    surprise" is surprise alone at share x the strength (a tinge, not the full mood). A second mood equal to the first, or
    neutral, is none."""
    mood = sheet.get("mood") if sheet.get("mood") in MOODS else "neutral"
    mood2 = sheet.get("mood2") if sheet.get("mood2") in MOODS else "neutral"
    mix = MOOD_MIX.get(sheet.get("mix"), 0.0)
    if mood2 in ("neutral", mood) or not mix:
        return mood, None, 0.0, 1.0
    if mood == "neutral":
        return mood2, None, 0.0, mix
    return mood, mood2, mix, 1.0


def mood_fields(sheet, facts):
    """A sheet's mood as a line's request takes it: {mood ("auto": the voice's usual delivery), mood2, mood_mix,
    mood_strength (None: the engine's default)}, with only what the speech model can do (facts: services/speak.facts).
    A mood that cannot be turned down is not put on a line that asks for a touch of it."""
    usual_ = {"mood": "auto", "mood2": None, "mood_mix": 0.0, "mood_strength": None}
    contract = lambda m: "sad" if m == "melancholic" else m  # speak/1 names no melancholic: a plugin may drop it
    mood, mood2, mix, factor = moods_of(sheet)
    mood, mood2 = contract(mood), contract(mood2)
    strength = sheet.get("strength") if sheet.get("strength") in MOOD_LEVELS else "medium"
    if mood == "neutral" or (not facts.get("strength") and (factor < 1 or strength == "light")):
        return usual_
    mixed = bool(facts.get("mix") and mood2 and mood2 != mood)
    return {"mood": mood, "mood2": mood2 if mixed else None, "mood_mix": mix if mixed else 0.0,
            "mood_strength": round(MOOD_LEVELS[strength] * factor, 2) if facts.get("strength") else None}


def mood_words(sheet):
    """A sheet's mood in words for prompts and logs: 悲伤, or 悲伤夹杂害怕 / 悲伤与害怕各半."""
    mood, mood2, mix, factor = moods_of(sheet)
    if factor < 1:
        return f"平静中{'带着' if factor >= 0.5 else '略带'}{MOOD_ZH[mood]}"
    return MOOD_ZH[mood] if not mood2 else f"{MOOD_ZH[mood]}与{MOOD_ZH[mood2]}各半" if mix >= 0.5 else f"{MOOD_ZH[mood]}夹杂{MOOD_ZH[mood2]}"


def delivery(r):
    return "、".join([MOOD_ZH.get(r.get("emotion"), "平静")] + [WORD[k][r[k + "_level"]] for k in ("rate", "f0", "loud") if r.get(k + "_level")])


def english(text):
    """True when a text is written in Latin letters rather than Chinese characters (for the language of the director's reasons)."""
    han = sum(1 for c in text if "\u4e00" <= c <= "\u9fff")
    return sum(1 for c in text if c.isascii() and c.isalpha()) > 3 * han


def usual(bank, voice):
    """A voice's usual pitch (median F0 of its clips, Hz) and level (median loudness, dB), or None."""
    rs = [r for r in bank.get(voice, []) if r.get("f0") and r.get("loud") is not None]
    if len(rs) < 3:
        return None
    med = lambda xs: sorted(xs)[len(xs) // 2]
    return med([r["f0"] for r in rs]), med([r["loud"] for r in rs])


def measured(r, base):
    """A clip's delivery with its pitch and volume as numbers relative to its voice's usual (base = usual())."""
    if not base or not r.get("f0") or r.get("loud") is None:
        return delivery(r)
    return f"{delivery(r)}（pitch {round(100 * (r['f0'] / base[0] - 1)):+d}、volume {round(r['loud'] - base[1]):+d}）"


def usable(bank, voice):
    """Clips fit to copy a delivery from: those with a measured delivery (pace, or at least pitch; a clip whose words
    were not recognised has no pace), not the noisiest third of the voice (a cleaner clip is copied more faithfully)."""
    refs = [r for r in bank.get(voice, []) if r.get("rate_level") or r.get("f0_level")]
    if len(refs) < 6:
        return refs
    cut = sorted(r.get("quality", 0) for r in refs)[len(refs) // 3]
    return [r for r in refs if r.get("quality", 0) >= cut]


def examples(bank, voice, k=6):
    """Real performances that show the range of this voice: the clip at each end of pace, pitch and loudness (cleanest first)."""
    refs, out = sorted(usable(bank, voice), key=lambda r: -r.get("quality", 0)), []
    for key in ("rate", "f0", "loud"):
        for lv in ("low", "high"):
            c = next((r for r in refs if r.get(key + "_level") == lv and r not in out and r.get("ctx_before")), None)
            if c:
                out.append(c)
    return out[:k]


def closeness(r, sheet):
    s = sum(1 - abs(LV.index(r[k + "_level"]) - LV.index(sheet[k])) / 2 for k in ("rate", "f0", "loud") if r.get(k + "_level"))
    return s + (r.get("emotion_scores") or {}).get(sheet["mood"], 1.0 if r.get("emotion") == sheet["mood"] else 0.0)


# ---- shared by the passage prompts
# Added when the whole text was read first (summarize): who is who and where the story goes
LABEL_STORY = """

Background of the whole story, for context only:
{story}"""
LABEL_CONTEXT = 300  # characters of the text before the line shown to the director as its situation
# Added when the user says how the whole performance should feel (direct's brief)
BRIEF = """

The producer's creative brief for the whole performance. Let it colour how a line is said where the text supports it. It never adds a feeling, a sound or an event the text does not show, and never changes the form of the answer:
{brief}"""
BRIEF_MAX = 1000  # characters of it shown: it is sent again with every passage


def brief_text(brief, log=print):
    """The creative brief as it is added to a prompt, "" for none."""
    brief = str(brief or "").strip()
    if len(brief) > BRIEF_MAX:
        log(f"director: only the first {BRIEF_MAX} characters of the brief are used")
        brief = brief[:BRIEF_MAX].rstrip()
    return BRIEF.format(brief=brief) if brief else ""


# ---- mode "words": free words for VoxCPM2. Its makers' format (voxcpm.readthedocs.io usage guide and cookbook; the
# technical report, section 3.6): the instruction goes in parentheses before the text; with a speaker's clip "the
# reference provides the timbre, and the parenthesized instruction controls the style"; style means emotion, speaking
# rate, pitch, energy and emphasis; their examples are a few comma-separated phrases in the language of the text
# ("slightly faster, cheerful tone", "稍快一点，欢快的语气"). The prompt asks for exactly that.
# VoxCPM2's non-verbal markers: the cookbook's "recommended tags", exactly as spelled there ("Lowercase tags such as
# [laughing] usually work better"; "Stick to the recommended tags and use them sparingly"); inserted into the text
# (voxcpm.readthedocs.io/en/latest/cookbook.html). Where in the text the docs do not say; the studio puts it at the start.
SOUND_TAGS = {"laughing": "(laughs, or says the line laughing)", "sigh": "(a sigh)", "Uhm": "(hesitation, thinking)", "Shh": "(hushing someone)",
              "Surprise-wa": "(a surprised wa)", "Surprise-yo": "(a surprised yo)", "Dissatisfaction-hnn": "(a displeased hnn)",
              "Question-ah": "(a questioning ah)", "Question-ei": "(a questioning ei)", "Question-en": "(a questioning en)", "Question-oh": "(a questioning oh)"}
WORDS_FORM = """two to four short phrases separated by commas, in the line's language (Chinese separated by "，"): the feeling first (remorseful, 带着歉意, 紧张), then, only where it differs from the speaker's usual voice, loudness, pitch or pace (soft voice, 压低声音, slightly faster, 语速稍慢); "slightly"/"very" ("稍微"/"非常") for how strongly. Never the voice itself (gender, age, timbre, accent), pauses, timings, numbers, quotation marks or a word to stress: the model may read them aloud. E.g. "remorseful, soft voice"; "excited, loud, slightly faster"; "带着歉意，声音低沉"; "紧张，压低声音，语速稍快"."""
PASSAGE_WORDS_PROMPT = """You direct an audiobook read by one reader: the narrator and every character. Decide how each listed line of the passage is said. A line shows its number, speaker and, in brackets, its language.

The text before:
{context}

The passage:
{passage}

Answer with:
- situation: one short sentence on what happens and how the feelings move, in the passage's language.
- for each listed line:
  words: "none" or how it is said, """ + WORDS_FORM + """{sound}
Most lines of a story are said in the speaker's ordinary way: "none"; where the manner only colours a line, keep it slight.
Narration is told to a listener, not acted: it takes the mood of what it tells (a death sadly, a danger with dread, a reunion gladly), lightly, in one or two phrases; plain telling and speech tags ("he said sadly") are "none". The narrator never whispers, shouts or laughs because a character does.
Let the words follow how the feeling changes from line to line; the same words twice only when the feeling stays.
A line marked "goes on with line N" is the same speech, cut off by a short tag ("he added:") or its length: give it line N's words (those shown in the mark were decided before), unless its own text turns.
For such a line also answer manner: "same" when it is said as line N was, "changes" when the tag between them or its own text changes how it is said.

Lines to decide: {numbers}"""
# asked only of a speech model that can make sounds
SOUND_ASK = """
  sound: "none" or a sound the speaker makes at the start of the line, one of: {sounds}. Only when the text shows that sound; never for narration."""
WORDS_LINE = llm.obj({"words": {"type": "string"}, "sound": {"type": "string", "enum": ["none"] + list(SOUND_TAGS)}})


def sounds_for(model):
    """The sound markers a speech model can make, in SOUND_TAGS's order: those of SOUND_TAGS its plugin's manifest lists
    in [op.direction] events vocab. model: the speech model's id (services/speak.model_id) or that list itself. VoxCPM2
    lists all of them; Drama 3 one marker per point tag it has (a line that has another marker of the same tag is
    still spoken with the tag); IndexTTS none (its delivery comes from a clip)."""
    if isinstance(model, str):
        from kakapo.services import speak  # here: it imports this module's neighbours

        model = speak.facts_of(model)["sounds"]
    return [k for k in SOUND_TAGS if k in model]


def known_sounds(sounds=None):
    """The markers to offer: all of SOUND_TAGS when the caller names none (None), else those of the list, which may be empty."""
    return [k for k in (SOUND_TAGS if sounds is None else sounds) if k in SOUND_TAGS]


def sound_field(sounds=None):
    """The answer's field for a sound, {} for a model that makes none."""
    kinds = known_sounds(sounds)
    return {"sound": {"type": "string", "enum": ["none"] + kinds}} if kinds else {}


def sound_ask(sounds=None):
    return SOUND_ASK.format(sounds=sound_menu(sounds)) if known_sounds(sounds) else ""


def words_line(sounds=None, *, continues=False):
    """The answer for one line, with the sounds the speech model can make (default: all of SOUND_TAGS; none of them: no
    question about a sound).
    continues: the line goes on with an earlier part of the same speech; the model says whether its manner changes."""
    fields = {"words": {"type": "string"}, **sound_field(sounds)}
    if continues:
        fields["manner"] = {"type": "string", "enum": ["same", "changes"]}
    return llm.obj(fields)


def sound_menu(sounds=None):
    """The sounds as the prompt lists them: '"sigh" (a sigh); ...'."""
    return "; ".join(f'"{k}" {SOUND_TAGS[k]}' for k in known_sounds(sounds))


WORDS_PASSAGE = 8  # lines decided in one request: the director sees how the feeling moves through them
WORDS_MAX = 100  # characters kept of a description (the makers' examples are 10 to 60)


# the feeling a direction in words starts with, as the bank's moods (MERaLiON-SER's labels): the director writes the
# feeling first ("愤怒，声音很大"), so the earliest of these words decides; a longer word wins at the same place (惊恐)
FEELINGS = {
    "angry": "愤怒 不满 生气 发怒 恼怒 恼火 气愤 怒 暴躁 不耐烦 呵斥 训斥 吼 骂 咬牙 angry anger furious irritat annoy shout yell rage snapp",
    "sad": "悲伤 沉重 苍凉 悲凉 难过 伤心 悲痛 哀伤 哀 哽咽 哭 沉痛 低落 失落 凄 惆怅 黯然 sad sorrow grief griev tearful mourn melanchol crying sob",
    "happy": "高兴 开心 欢喜 喜悦 欢快 兴奋 得意 愉快 轻快 喜 笑着 笑意 欢 happy joy cheer excit delight glad laugh",
    "fearful": "害怕 恐惧 惊恐 惊慌 慌张 紧张 颤抖 发抖 畏惧 胆怯 怕 afraid fear scared terrif frighten nervous anxious trembl panic",
    "surprised": "惊讶 吃惊 诧异 震惊 惊奇 难以置信 意外 惊 surpris astonish shock amaz disbelie startl",
    "disgusted": "厌恶 嫌弃 鄙夷 不屑 轻蔑 恶心 冷笑 讥讽 嘲讽 讽刺 disgust contempt scorn sneer disdain mock",
}


def feeling_of(words):
    """The mood a line's words start with ("略带悲伤，声音轻" -> sad), or None (no feeling named: "语速稍慢")."""
    low = str(words or "").lower()
    found = [(low.find(w), -len(w), mood) for mood, ws in FEELINGS.items() for w in ws.split() if w in low]
    return min(found)[2] if found else None


def tidy_words(s):
    """A description as it goes to VoxCPM2: one line, no brackets, "" for none."""
    s = " ".join(str(s or "").split()).strip().strip("()（）[]【】")
    if len(s) > 1 and (s[0], s[-1]) in (('"', '"'), ("'", "'"), ("“", "”")):  # quotes around the whole answer (not a quoted word at its end)
        s = s[1:-1].strip()
    return "" if s.lower() in ("none", "no", "n/a", "无", "没有", "") else s[:WORDS_MAX].rstrip("，, ")


def copies_dialogue(words, text):
    """Catch a line returned as its own style prefix, including a copy cut off by WORDS_MAX."""
    def spoken(s):
        return "".join(c for c in s.casefold() if c.isalnum())

    prefix = spoken(words)
    return bool(prefix) and prefix == spoken(tidy_words(text))


def lang_of(text):
    """The language a line's words are asked in, told by its script: "Chinese" or "Japanese" for a line with Chinese
    characters or kana, "Korean", "English" for Latin letters, and for other scripts the script itself ("Cyrillic script").
    A line with no letters is "Chinese", as before."""
    cjk = re.findall(r"[\u2e80-\u9fff\uf900-\ufaff]", text)
    if cjk:
        kana = sum(1 for c in cjk if "\u3041" <= c <= "\u30ff" and c not in "・ー")
        return "Japanese" if 4 * kana > len(cjk) else "Chinese"
    scripts = Counter(unicodedata.name(c, "").split(" ")[0] for c in text if c.isalpha())
    script = scripts.most_common(1)[0][0] if scripts else ""
    return {"": "Chinese", "CJK": "Chinese", "LATIN": "English", "FULLWIDTH": "English", "HANGUL": "Korean", "HALFWIDTH": "Japanese"}.get(script) or f"{script.capitalize()} script"


def same_language(words, text):
    """A description fits its line: some Chinese characters (or kana) for a Chinese or Japanese line, none for a line in
    Latin letters, the line's own script for any other."""
    has_cjk, lang = bool(re.search(r"[\u2e80-\u9fff\uf900-\ufaff]", words)), lang_of(text)
    return has_cjk if lang in ("Chinese", "Japanese") else not has_cjk if lang == "English" else lang_of(words) == lang


TAG_MAX = 30  # characters of narration that can stand between two parts of one speech ("想了想，又补上一句：")


def goes_on(L, n):
    """The number of the line whose speech line n goes on with, or None: the same character (not the narrator) speaking
    in line n-1, or in line n-2 with only a short narration between them that leads into speech (it ends in a colon or
    a comma), as in "……带着绳子铁锹！" / 想了想，怕人不够，又补上一句： / "来的算五个工分！……"."""
    who = lambda m: L[m - 1].get("label") or L[m - 1].get("voice")
    if n < 2 or who(n) in (None, "", "NARRATOR", "OTHER"):
        return None
    if who(n - 1) == who(n):
        return n - 1
    tag = L[n - 2].get("text") or ""
    if n >= 3 and who(n - 1) == "NARRATOR" and who(n - 2) == who(n) and len(tag) <= TAG_MAX and tag.rstrip()[-1:] in "：:，,":
        return n - 2
    return None


def passages(L, nums):
    """Consecutive runs of at most WORDS_PASSAGE lines; one speech broken up is not cut between runs."""
    runs, cur = [], []
    for n in sorted(nums):
        full = len(cur) >= WORDS_PASSAGE and not (goes_on(L, n) in cur and len(cur) < WORDS_PASSAGE + 3)
        if cur and (n != cur[-1] + 1 or full):
            runs.append(cur)
            cur = []
        cur.append(n)
    if cur:
        runs.append(cur)
    return runs


# ---- mode "mood": the mood of each line by name, for a model that takes neither words nor a clip
MOOD_NAMES = [m for m in MOODS if m != "melancholic"]  # speak/1's names (mood_fields)
PASSAGE_MOOD_PROMPT = """You direct an audiobook read by one reader: the narrator and every character. Decide the mood each listed line of the passage is said in. A line shows its number and speaker.

The text before:
{context}

The passage:
{passage}

Answer with:
- situation: one short sentence on what happens and how the feelings move, in the passage's language.
- for each listed line:
  mood: the speaker's feeling as this line is said. "neutral" unless the text shows one: urgency, warning, seriousness or emphasis alone is "neutral"; "angry" is real anger and "disgusted" real disgust.
  strength: "light", "medium" or "strong"; "light" for "neutral".{mix}{sound}
Most lines of a story are "neutral".
Narration is told to a listener, not acted: at most the mood of what it tells, and then "light". Plain telling and speech tags ("he said sadly") are "neutral".
Let the mood follow how the feeling changes from line to line. A line marked "goes on with line N" is the same speech cut off by a short tag: give it line N's mood unless its own text turns.

Lines to decide: {numbers}"""
MIX_ASK = """
  mood2 and mix: a second feeling heard in the same line, and how much of it: "some" or "half". One feeling: mood2 "neutral" and mix "none"."""


def direct_moods(L, nums, on_progress=None, log=print, parallel=None, should_stop=None, story=None, sounds=None, facts=None, brief=""):
    """Mode "mood": {line number (str): {sheet, mood, mood2, mood_mix, mood_strength, sound, reason}} (mood_fields). A line
    the LLM gives no answer for is left out, so it keeps the mood it has. sounds: as direct_words. facts: what the speech
    model takes (services/speak.facts); a second mood is asked for only when it mixes them."""
    facts = facts or {}
    extra = (LABEL_STORY.format(story=story_text(story)) if story_text(story) else "") + brief_text(brief, log)
    line = {"mood": {"type": "string", "enum": MOOD_NAMES}, "strength": {"type": "string", "enum": STRENGTHS}}
    if facts.get("mix"):
        line.update(mood2={"type": "string", "enum": MOOD_NAMES}, mix={"type": "string", "enum": MIXES})
    line.update(sound_field(sounds))
    stopped, t0, out, done = should_stop or (lambda: False), time.time(), {}, 0

    def passage(ns):
        if stopped():
            return ns, None
        a, b = max(1, ns[0] - 3), min(len(L), ns[-1] + 2)
        mark = lambda m: f" (goes on with line {goes_on(L, m)})" if goes_on(L, m) else ""
        shown = "\n".join(f"[{m}] {name(L[m - 1].get('label') or L[m - 1]['voice'])}{mark(m)}: {L[m - 1]['text']}" for m in range(a, b + 1))
        prompt = PASSAGE_MOOD_PROMPT.format(context="".join(x["text"] for x in L[:a - 1])[-LABEL_CONTEXT:] or "(none)", passage=shown,
                                            numbers=", ".join(str(m) for m in ns), mix=MIX_ASK if facts.get("mix") else "", sound=sound_ask(sounds))
        try:
            return ns, llm.ask(prompt + extra, llm.obj({"situation": {"type": "string"}, **{str(m): llm.obj(line) for m in ns}}), max_tokens=200 + 60 * len(ns))
        except Exception as ex_:
            log(f"director: no answer for lines {ns[0]}-{ns[-1]} ({ex_}); they keep the mood they have")
            return ns, {}

    with ThreadPoolExecutor(max(1, parallel or llm.slots())) as pool:
        for ns, res in pool.map(passage, passages(L, nums)):
            if res is None:
                continue
            for n in ns:
                done += 1
                a = res.get(str(n)) if isinstance(res, dict) else None
                if not isinstance(a, dict) or a.get("mood") not in MOODS:
                    continue
                sheet = dict(PLAIN, why=str(res.get("situation") or ""), **{k: a[k] for k in ("mood", "mood2", "mix", "strength") if isinstance(a.get(k), str)})
                narrator = (L[n - 1].get("label") or L[n - 1]["voice"]) == "NARRATOR"  # does not sigh or laugh because a character does
                sound = a.get("sound") if not narrator and a.get("sound") in known_sounds(sounds) else "none"
                out[str(n)] = {"sheet": dict(sheet, sound=sound), **mood_fields(sheet, facts), "sound": sound, "reason": "mood"}
                msg = f"#{n} {name(L[n - 1]['voice'])}: {mood_words(sheet)}" + (f" · [{sound}]" if sound != "none" else "")
                log(msg)
                if on_progress:
                    on_progress("direct", done / len(nums), (time.time() - t0) / done * (len(nums) - done), msg)
    return out


def direct_words(L, nums, on_progress=None, log=print, parallel=None, should_stop=None, story=None, sounds=None, brief=""):
    """Mode "words" (VoxCPM2, Drama 3): for each line a short description of its delivery in the model's own form, or "" (none).
    sounds: the markers the speech model can make (default: all of SOUND_TAGS, VoxCPM2's; Drama 3 has tags for some,
    plugins/fishaudio.drama3/drama3_text.py POINT_TAGS): only these are offered, so the director never picks a sound that would be dropped.
    Returns {line number (str): {sheet, words, reason}}. The lines are decided a passage at a time (WORDS_PASSAGE
    consecutive lines, shown with the lines around them and the story's background), so the words can follow how the
    feeling moves from line to line; each line is told its language."""
    background, wishes = story_text(story), brief_text(brief, log)
    asked = set(nums)
    stopped = should_stop or (lambda: False)
    t0 = time.time()

    def passage(ns, note=""):
        if stopped():
            return ns, None
        a, b = max(1, ns[0] - 3), min(len(L), ns[-1] + 2)
        def mark(m):  # one speech broken up: which line it goes on with, and that line's words when they were decided before
            k = goes_on(L, m)
            if k is None:
                return ""
            said = tidy_words(L[k - 1].get("words")) if k not in asked else ""  # line k decided anew in this request: its old words do not count
            return f", goes on with line {k}" + (f": {said}" if said else "")
        shown = "\n".join(f"[{m}] {name(L[m - 1].get('label') or L[m - 1]['voice'])} ({lang_of(L[m - 1]['text'])}{mark(m)}): {L[m - 1]['text']}" for m in range(a, b + 1))
        prompt = PASSAGE_WORDS_PROMPT.format(context="".join(x["text"] for x in L[:a - 1])[-LABEL_CONTEXT:] or "(none)", passage=shown, numbers=", ".join(str(m) for m in ns),
                                             sound=sound_ask(sounds))
        try:
            return ns, llm.ask(prompt + (LABEL_STORY.format(story=background) if background else "") + wishes + note,
                               llm.obj({"situation": {"type": "string"},
                                        **{str(m): words_line(sounds, continues=goes_on(L, m) is not None) for m in ns}}), max_tokens=200 + 90 * len(ns))
        except Exception as ex_:
            log(f"director: no answer for lines {ns[0]}-{ns[-1]} ({ex_}); using the usual delivery")
            return ns, {}

    def answer(res, n):
        a = res.get(str(n)) if isinstance(res.get(str(n)), dict) else {"words": res.get(str(n))}
        return a, tidy_words(a.get("words"))

    with ThreadPoolExecutor(max(1, parallel or llm.slots())) as pool:
        answers = [(ns, res) for ns, res in pool.map(passage, passages(L, nums)) if res is not None]
    # the speech model takes a description in the line's own language: lines described in another (the 27B once wrote a
    # Chinese passage's directions in English) are asked once more, told which language each needs; still wrong: none
    wrong = [n for ns, res in answers for n in ns if answer(res, n)[1] and not same_language(answer(res, n)[1], L[n - 1]["text"])]
    if wrong and not stopped():
        note = "\n\nWrite the words of " + "; ".join(f"line {n} in {lang_of(L[n - 1]['text'])}" for n in wrong) + ": each line's words in that line's own language."
        _, again = passage(wrong, note)
        for ns, res in answers:
            for n in ns:
                if n in wrong and again and same_language(answer(again, n)[1], L[n - 1]["text"]):
                    res[str(n)] = again[str(n)]
    out, done = {}, 0
    # Whether a later part of one speech changes manner is the model's reading of the tag between the parts.
    changes = {n for ns, res in answers for n in ns if answer(res, n)[0].get("manner") == "changes"}
    for ns, res in answers:
        why = str(res.get("situation") or "no direction: the voice's usual delivery")
        for n in ns:
            a, words = answer(res, n)
            if words and not same_language(words, L[n - 1]["text"]):
                log(f"director: line {n}'s words are not in its language ({words!r}), also when asked again; using none")
                words = ""
            if words and copies_dialogue(words, L[n - 1]["text"]):
                log(f"director: line {n} copied its dialogue into the delivery, using the voice's usual delivery")
                words = ""
            how = {"sound": a.get("sound") if a.get("sound") in known_sounds(sounds) else "none"}
            if (L[n - 1].get("label") or L[n - 1]["voice"]) == "NARRATOR":
                how["sound"] = "none"  # a narrator does not sigh or laugh because a character does
            out[str(n)] = {"sheet": dict(PLAIN, why=why, words=words, **how), "words": words, **how, "reason": "words"}
            done += 1
            msg = f"#{n} {name(L[n - 1]['voice'])}: {words or 'none'}" + (f" · [{how['sound']}]" if how["sound"] != "none" else "")
            log(msg)
            if on_progress:
                on_progress("direct", done / len(nums), (time.time() - t0) / done * (len(nums) - done), msg)
    # one speech broken up by a narration tag is said one way: its later part takes the words of the part it goes on with (decided now, or
    # before and sent with the lines). Small chat models may give the two halves different directions.
    for n in sorted(int(x) for x in out):
        k = goes_on(L, n)  # only across a narration tag: two lines in a row ("什么？" / "唉，算了。") can be two turns of feeling
        if k != n - 2 or n in changes:
            continue
        head = out[str(k)]["words"] if str(k) in out else tidy_words(L[k - 1].get("words"))
        if head and copies_dialogue(head, L[n - 1]["text"]):
            continue
        if (str(k) in out or head) and head != out[str(n)]["words"] and (not head or same_language(head, L[n - 1]["text"])):
            log(f"director: line {n} goes on with line {k}'s speech: {head or 'none'} (was {out[str(n)]['words'] or 'none'})")
            out[str(n)]["words"] = out[str(n)]["sheet"]["words"] = head
    return out


def direct(L, groups, bank, before=8, after=3, shortlist=10, on_progress=None, log=print, parallel=None, explain=False, should_stop=None, mode="clips",
           story=None, sounds=None, facts=None, brief=""):
    """L: all lines of the text [{voice, label, text}]; groups: lists of 1-based line numbers to direct (each list = one passage).
    parallel: LLM requests in flight at once (None: as many as the model was loaded to take, llm.slots()). explain: also ask for a one-sentence
    reason for each clip choice; the choice is generated before the reason, so leaving it out saves time without changing the choice.
    should_stop: a function asked before every LLM request; once it says yes no further request is made, and what was
    decided so far is returned (lines without a choice have no delivery_id).
    mode: "clips", "words" or "mood" (see the module text; services/speak.facts `direct` says which a model takes). story: summarize()'s result for the whole text, shown with every passage.
    sounds: in modes "words" and "mood", the sound markers the speech model can make (direct_words).
    facts: what the speech model takes (services/speak.facts), for its moods: mode "mood", and in mode "clips" the lines
    whose voice has no clip to copy, which then get mood_fields. brief: how the user wants the whole performance to feel.
    Returns {line number (str): {sheet, delivery_id, delivery_text, delivery_was, reason, shortlist}} in mode "clips" (a line
    whose voice has no clip to copy keeps its sheet and gets no delivery_id); for the others see direct_words, direct_moods."""
    if mode not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}")
    if mode == "words":
        return direct_words(L, [n for g in groups for n in g], on_progress, log, parallel, should_stop, story, sounds, brief)
    if mode == "mood":
        return direct_moods(L, [n for g in groups for n in g], on_progress, log, parallel, should_stop, story, sounds, facts, brief)
    wishes, answered = brief_text(brief, log), set()
    stopped = should_stop or (lambda: False)
    show = lambda n: f"[{n}] {name(L[n - 1].get('label') or L[n - 1]['voice'])}：{L[n - 1]['text']}"
    nums = [n for g in groups for n in g]
    out, t0 = {}, time.time()

    def sheets_for(g):
        if stopped():
            return {}
        voices = sorted({L[n - 1]["voice"] for n in g}, key=lambda v: v != "NARRATOR")
        ex = ""
        for v in voices:
            base = usual(bank, v)
            for r in examples(bank, v):
                ex += f"- {name(v)}｜前文：{' '.join(r['ctx_before'][-2:])}｜台词：{r['text']}｜实际演绎：{measured(r, base)}\n"
        ctx_b = "\n".join(show(n) for n in range(max(1, g[0] - before), g[0]))
        ctx_a = "\n".join(show(n) for n in range(g[-1] + 1, min(len(L), g[-1] + after) + 1))
        prompt = ("你是有声书的配音导演，一位播讲人演播旁白和所有角色。根据上下文为【正文】每一句定播讲方式。\n"
                  "mood：主要情绪。说话人明显带有该情绪时才选 happy / angry / sad / melancholic / surprised / fearful / disgusted"
                  "（melancholic 是低落消沉，sad 是悲伤哽咽）。angry 仅指真的发火，disgusted 仅指真的嫌恶；着急、催促、严肃、警告、无奈、强调"
                  "都选 neutral（确实害怕或吃惊时选 fearful / surprised），用 rate、pitch、volume 体现。旁白通常 neutral。\n"
                  "mood2 与 mix：两种情绪混合时（又惊又怕、苦笑、强作镇定等），mood2 填次要情绪，mix 填 some（一点）或 half（各半）；"
                  "平静中略带情绪：mood 填 neutral、mood2 填该情绪、mix 填 some；情绪单一：mood2 填 neutral、mix 填 none。不要为了混合而混合。\n"
                  "strength：light / medium / strong，mood 为 neutral 时填 light。\n"
                  "rate：语速，相对该角色平时 low / normal / high。\n"
                  "pitch：比该角色平时高（+）低（-）的百分比，-40 到 +100；volume：比平时响（+）轻（-）的分贝，-12 到 +12；平铺直叙都是 0。"
                  "需要时要大胆：高声呼喊、惊叫 pitch +50 到 +90、volume +8 到 +12；激动 pitch +25、volume +5；"
                  "耳语 pitch -10、volume -8；疲惫低落 pitch -15、volume -4。\n"
                  "phrases：句内语气明显变化时，按原文顺序切成 2 到 4 段（拼起来与原句一字不差），每段给 pitch、volume、"
                  "pace（相对整句的百分比，40 到 160；拖长 50 到 70，短促 110 到 130）和 hold（该段末字拖长：none / long / very long）。"
                  "例如“各就各位，预备——跑！”：“各就各位，”+20、+4、90、long；“预备——”+35、+6、55、very long；“跑！”+80、+12、120、none。"
                  "语气不变时为空数组。\n"
                  "hold：整句末字是否拖长（如“来人啊——”、叫卖），一般 none；有 phrases 时 none。\n"
                  "why：一句理由，不超过20字，用台词的语言写。\n"
                  + (f"\n全文的背景，仅供参考：\n{story_text(story)}\n\n" if story else "")
                  + (f"{wishes}\n\n" if wishes else "")
                  + "这位播讲人真实演播的例子（各角色语速、音调、音量两端），用来了解他的习惯：\n" + ex
                  + (f"\n【前文】\n{ctx_b}\n" if ctx_b else "") + "\n【正文】\n" + "\n".join(show(n) for n in g) + (f"\n\n【后文】\n{ctx_a}" if ctx_a else "")
                  + "\n\n只输出JSON，键为正文各句的编号。"
                  # said in Chinese above, but a prompt in Chinese still gets Chinese reasons: for English lines say it in English too
                  + ("\nThe lines are in English: write every \"why\" in English." if english(" ".join(L[n - 1]["text"] for n in g)) else ""))
        try:
            res = llm.ask(prompt, llm.obj({str(n): SHEET for n in g}), max_tokens=260 * len(g) + 300)
        except Exception as ex_:  # a chapter must not stop for one passage: these lines keep their voice's usual delivery
            log(f"director: no sheet for lines {g[0]}-{g[-1]} ({ex_}); using the usual delivery")
            res = {}
        answered.update(n for n in g if isinstance(res.get(str(n)), dict))
        return {str(n): {"sheet": tidy(res.get(str(n)), L[n - 1]["text"])} for n in g}

    def choose(n):
        if stopped() or str(n) not in out:
            return n, None, None, []
        l, sheet = L[n - 1], out[str(n)]["sheet"]
        cands = sorted(usable(bank, l["voice"]), key=lambda r: (-closeness(r, sheet), -r.get("quality", 0)))[:shortlist]
        if not cands:
            return n, None, None, cands
        if len(cands) == 1:
            return n, cands[0], "only clip", cands
        lst = "\n".join(f"{i + 1}. 前文：{' '.join((r.get('ctx_before') or [])[-3:])}｜台词：{r['text']}｜实际演绎：{delivery(r)}" for i, r in enumerate(cands))
        ctx = "\n".join(show(m) for m in range(max(1, n - 4), n))
        s = sheet
        prompt = ("你是有声书的配音导演。下面的【目标句】需要按【导演要求】来演播。候选项是同一位播讲人为同一角色真实演播过的句子，"
                  "各带当时的前文和实际演绎方式。请选出一个：其情境、语气和说话方式与目标句最接近，适合让目标句照着它的语气来读。"
                  "优先看情境和语气是否相近；候选的情绪标签是自动识别的，可能不准，仅供参考。不要选语气明显过火的候选"
                  "（例如目标句只是冷静分析，就不要选争吵或喊叫的句子）。\n"
                  f"\n【前文】\n{ctx}\n【目标句】\n{show(n)}\n【导演要求】{mood_words(s)}、{WORD['rate'][s['rate']]}、{WORD['f0'][s['f0']]}、{WORD['loud'][s['loud']]}（{s['why']}）\n"
                  f"\n【候选】\n{lst}\n\n只输出JSON：choice 为候选编号" + ("，why 用一句话说明（不超过30字）。" if explain else "。"))
        answer = {"choice": {"type": "integer", "minimum": 1, "maximum": len(cands)}}
        if explain:
            answer["why"] = {"type": "string"}
        try:
            res = llm.ask(prompt, llm.obj(answer), max_tokens=300 if explain else 40)
            return n, cands[min(max(res["choice"], 1), len(cands)) - 1], res.get("why", ""), cands
        except Exception as ex_:  # the candidates are sorted by how close their measured delivery is to the sheet: take the closest
            log(f"director: no choice for line {n} ({ex_}); using the clip whose delivery is closest to the sheet")
            return n, cands[0], "closest measured delivery (the LLM gave no usable answer)", cands

    with ThreadPoolExecutor(max(1, parallel or llm.slots())) as pool:
        for gi, res in enumerate(pool.map(sheets_for, groups)):
            out.update(res)
            if on_progress:
                on_progress("direct", (gi + 1) / len(groups), (time.time() - t0) / (gi + 1) * (len(groups) - gi - 1), f"passage {gi + 1}/{len(groups)}")
        t1 = time.time()
        for k, (n, c, why, cands) in enumerate(pool.map(choose, nums)):
            if c is None:  # no clip to copy: the mood by name, when the model takes one (a line without an answer keeps its own)
                if (facts or {}).get("mood") and n in answered and not stopped():
                    out[str(n)].update(mood_fields(out[str(n)]["sheet"], facts), reason="mood")
                continue
            sheet = out[str(n)]["sheet"]
            out[str(n)].update(delivery_id=c["id"], delivery_text=c["text"], delivery_was=delivery(c), reason=why, shortlist=[r["id"] for r in cands])
            msg = f"#{n} {name(L[n - 1]['voice'])}: {mood_words(sheet)}/{sheet['rate']}/{sheet['f0']}/{sheet['loud']} -> {c['id']} ({delivery(c)})"
            log(msg)
            if on_progress:
                on_progress("choose", (k + 1) / len(nums), (time.time() - t1) / (k + 1) * (len(nums) - k - 1), msg)
    return out


def main(argv=None):
    from kakapo.progress import Progress

    ap = argparse.ArgumentParser(prog="kakapo direct", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("lines", help="line list of the text: [{label, voice, text}]")
    ap.add_argument("--pick", default="", help="1-based line ranges to direct, e.g. 22-28,55-59 (default: all); each range is one passage")
    ap.add_argument("--name", default="lines", help="output name: deliverables/<name>_director.json")
    ap.add_argument("--before", type=int, default=8, help="lines of story shown before a passage")
    ap.add_argument("--after", type=int, default=3, help="lines of story shown after a passage")
    ap.add_argument("--shortlist", type=int, default=10, help="how many candidate clips the LLM chooses from")
    ap.add_argument("--parallel", type=int, default=2, help="LLM requests in flight at once")
    ap.add_argument("--explain", action="store_true", help="also ask for a reason for each clip choice (slower; the choice is the same)")
    ap.add_argument("--keep_llm", action="store_true", help="leave the LLM loaded (another LLM step follows)")
    args = ap.parse_args(argv)
    config.enter_workspace()
    config.require({args.lines: "the studio's split, or your own line list", "clone/bank/bank.json": "kakapo bank + moods + quality + delivery"})
    os.makedirs("deliverables", exist_ok=True)
    L = json.load(open(args.lines))
    bank = json.load(open("clone/bank/bank.json"))
    groups = [list(range(int(a), int(b or a) + 1)) for a, _, b in (g.partition("-") for g in args.pick.split(",") if g)] or [list(range(1, len(L) + 1))]
    nums = [n for g in groups for n in g]
    pr = Progress("director", f"Director {args.name}", f"{len(nums)} lines", [("load", 60), ("direct", 25 * len(groups)), ("choose", 12 * len(nums))])
    pr.start("load")
    llm.ensure()
    pr.done("load", "LLM ready")
    pr.start("direct")
    state = {"stage": "direct"}

    def prog(stage, frac, rem, msg):
        if stage != state["stage"]:
            pr.done(state["stage"])
            pr.start(stage)
            state["stage"] = stage
        pr.update(stage, frac, rem, msg)

    t0 = time.time()
    out = direct(L, groups, bank, args.before, args.after, args.shortlist, prog, lambda m: print(m, flush=True), args.parallel, args.explain)
    pr.done(state["stage"], f"{len(nums)} lines")
    pr.finish()
    json.dump(out, open(f"deliverables/{args.name}_director.json", "w"), ensure_ascii=False, indent=1)
    st = llm.STATS
    secs = time.time() - t0
    print(f"director: {len(nums)} lines in {secs:.0f}s ({secs / max(len(nums), 1):.1f} s per line) · {st['calls']} LLM calls · "
          f"{st['prompt_tokens']} prompt + {st['completion_tokens']} output tokens -> deliverables/{args.name}_director.json", flush=True)
    if not args.keep_llm:
        llm.unload()


if __name__ == "__main__":
    main()
