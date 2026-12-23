"""High-confidence performance cues from adjacent narration.

The previous complete line must be a dialogue tag naming this speaker.
Do not resolve pronouns, search the character's own dialogue, infer from
other cast members, or turn every mention of quiet speech into a whisper.

This is a no-model recipe: the Reviewer, take repair and listening run it
without a chat model. Its only use is to show a finding and offer a preview
the user confirms; it never changes a line by itself.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_NAME = re.compile(r"[^\W\d_]+(?:[ ’'·-][^\W\d_]+){0,4}")
_UNNAMED = {"he", "she", "they", "we", "i", "you", "it", "narrator", "other", "他", "她", "我", "你", "它", "他们", "她们", "旁白"}
_ENGLISH = re.compile(r"(?:whispered|(?:said|asked|replied) in a whisper)[.,:]?")
_GESTURE = re.compile(
    r"(?:leaned|leant|turned|bent|stepped|moved|glanced|covered|cupped|shielded|lifted|lowered)"
    r"(?: [a-z]+){0,10} and whispered[.,:]?"
)
# Qualifiers, nested subjects and contrasts make a two-verb tag ambiguous.
_CLAUSE = re.compile(
    r"\b(?:but|while|or|when|as|before|after|that|then|who|which|if|unless|until|without|no|nor|never|not|only|instead|almost|barely|nearly|could|would|might)\b"
)
_CHINESE = re.compile(
    r"(?:(?:低下[头頭]|俯下身|[转轉][过過]身|靠近(?:她|他|我)?|(?:用(?:手|手心|手掌|一只手))?[捂掩]住(?:[话話]筒|[麦麥]克[风風]|嘴巴?))[，,])?"
    r"(?:(?:[轻輕低][声聲])?耳[语語](?:道|[说說]道?)?|[凑湊贴貼]到?(?:她|他|我)?耳[边邊畔][，,]?(?:悄[声聲]|耳[语語])(?:道|[说說]道?)?)"
    r"[，。,:：.]?"
)

# Smiling, laughing at another person and almost laughing are ambiguous.
_LAUGH = {
    "laughed", "chuckled", "giggled", "laughed out loud", "let out a laugh",
    "笑出了声", "笑出了聲", "笑出声来", "笑出聲來", "哈哈大笑", "轻笑了两声", "輕笑了兩聲",
}


_EMOTION = {
    "angry": ("angry", "furious", "angrily", "生气了", "生氣了", "气愤地说", "愤怒地说", "怒道", "愤怒", "怒气", "怒意"),
    "fearful": ("afraid", "frightened", "scared", "terrified", "害怕了", "害怕地说", "恐惧", "恐懼", "恐慌", "害怕"),
    "sad": ("sad", "heartbroken", "sadly", "伤心地说", "悲伤", "悲傷", "悲痛", "难过"),
    "happy": ("delighted", "happy", "overjoyed", "happily", "开心地说", "高兴地说", "欢喜", "歡喜", "喜悦", "喜悅"),
    "surprised": ("surprised", "astonished", "惊讶地说", "惊讶", "惊奇", "驚訝"),
}
_AFFIRMED = re.compile(r"(?:was|sounded|seemed|said|asked|replied|spoke) ([a-z]+)")
_TONE = re.compile(r"的(?:声音|聲音|语气|語氣)[里裡]?(?:充满了|充滿了|透着|透著|满是|滿是|带着|帶著)([\u3400-\u9fff]{2,3})")
_PACE = {
    "fast": {"spoke quickly", "spoke rapidly", "said quickly", "asked quickly", "replied quickly", "语速很快", "語速很快", "飞快地说", "語速加快", "语速加快"},
    "slow": {"spoke slowly", "said slowly", "asked slowly", "replied slowly", "语速很慢", "語速很慢", "慢慢地说", "慢慢地說", "一字一顿地说", "一字一頓地說"},
}


@dataclass(frozen=True)
class Cue:
    line: int
    text: str
    kind: str
    target: str

    def source(self):
        return dict(line=self.line, text=self.text)


def _intent(text, speaker):
    if not isinstance(speaker, str) or len(speaker) > 60 or speaker.casefold() in _UNNAMED or not _NAME.fullmatch(speaker):
        return None
    name = speaker.casefold()
    line = " ".join(text.casefold().split())
    if not line.startswith(name):
        return None
    tag = line[len(name):]
    if not tag.startswith(" ") and tag.isascii():
        return None
    phrase = tag.strip()
    if (_CHINESE.fullmatch(phrase) or _ENGLISH.fullmatch(phrase)
            or (_GESTURE.fullmatch(phrase) and phrase.count(" and ") == 1 and not _CLAUSE.search(phrase))):
        return "whisper", "whisper"
    phrase = re.sub(r"[.,:，。：]$", "", phrase)
    if phrase.rstrip("!！") in _LAUGH:
        return "laughter", "laugh"
    for target, tags in _PACE.items():
        if phrase in tags:
            return "pace", target
    # Complete speech tags only. Do not label an emotion mentioned in
    # dialogue, a negated clause, or a question about another person.
    tone = _AFFIRMED.fullmatch(phrase) or _TONE.fullmatch(phrase)
    if tone or phrase.endswith(("说", "說", "道", "了")):
        for target, tags in _EMOTION.items():
            if (tone[1] if tone else phrase) in tags:
                return "emotion", target
    return None


def cue_for(chapter, index):
    """Bind the direction to the exact text and the one-based source line."""
    if not 0 < index < len(chapter):
        return None
    previous = chapter[index - 1]
    if (previous.get("label") or previous.get("voice")) != "NARRATOR":
        return None
    text = previous.get("text") or ""
    if not isinstance(text, str) or not text or len(text) > 180 or (previous.get("req") or {}).get("text", text) != text:
        return None
    if intent := _intent(text, chapter[index].get("label")):
        return Cue(index, text, *intent)
    return None
