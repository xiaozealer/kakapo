"""The edit a Finder batch applies and the translatable problems it can report. The chat model reads the request."""
from __future__ import annotations

from dataclasses import dataclass

AUDIO = ("wav", "mp3", "m4a", "flac")
VIDEO = ("mov", "mp4", "mkv", "webm")


class Problem(Exception):
    """Only authored, translatable messages may cross the native boundary."""

    def __init__(self, en, zh):
        super().__init__(en)
        self.en, self.zh = en, zh

    def in_language(self, lang):
        return self.zh if lang == "zh" else self.en


@dataclass(frozen=True)
class Edit:
    clean: bool = False
    target: float | None = None
    gain: float = 0
    audio: str | None = None
    extract: bool = False

    def output(self, source):
        if self.audio:
            return self.audio
        if source in VIDEO:
            return "wav" if self.extract else source
        return source if source in AUDIO else "wav"

    def summary(self, lang):
        actions = []
        if self.clean:
            actions.append("轻度降噪" if lang == "zh" else "Gentle noise reduction")
        if self.target is not None:
            actions.append(f"{self.target:g} LUFS")
        if self.gain:
            actions.append(f"{self.gain:+g} dB")
        if self.audio:
            actions.append(self.audio.upper())
        if self.extract and not self.audio:
            actions.append("提取音频" if lang == "zh" else "Extract audio")
        return " · ".join(actions) or ("原始音量" if lang == "zh" else "Original level")
