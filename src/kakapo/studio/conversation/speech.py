"""Bind a saved voice to a new speech clip, and pick the spoken language from the typed words."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import soundfile as sf

from kakapo.project.artifacts import sha256_file
from kakapo.project.model import ProjectError
from kakapo.studio import voice_audition
from kakapo.studio.chapter_review import stamp
from kakapo.tts import banks

if TYPE_CHECKING:
    from .attachments import Attachment


def language(words, default):
    if re.search(r"[\u3040-\u30ff]", words):
        return "ja"
    if re.search(r"[\uac00-\ud7af]", words):
        return "ko"
    if re.search(r"[\u3400-\u9fff]", words):
        return "zh"
    return "en" if re.search("[a-z]", words, re.I) else default


@dataclass(frozen=True)
class Actor:
    name: str
    bank: str
    ref: str
    path: Path
    transcript: str  # The reference recording's own words, never the user's.
    digest: str
    rights: dict

    @classmethod
    def lookup(cls, studio, project, name, t):
        engine = getattr(studio.workflow, "engine", None)
        choices = [key for key in engine.bank if key.casefold() == name.casefold()] if engine else []
        if len(choices) != 1 or not (ref := engine.pick_ref(choices[0])):
            raise ProjectError.refused(t("Choose a single saved voice by its exact name.", "请用声音库中唯一的完整名称指定声音。"))
        key = choices[0]
        root = Path(engine.root).resolve()
        if not ref.get("id") or not stamp(root, ref.get("audio")):
            raise ProjectError.refused(t("Select an available reference in Voices.", "请在声音库中选择可用的参考片段。"))
        rights = banks.rights(root, engine.bank_name, [key])[key]
        if rights["basis"] == "unknown":
            raise ProjectError.refused(t("Record permission for this voice in Voices before using it.", "请先在声音库中登记该声音的使用授权。"))
        if project.policy != "personal":
            raise ProjectError.refused(t("Use the editor to check the reference recording and model under the project’s licence policy.",
                                 "请在编辑器中按项目许可策略检查参考录音和模型。"))
        path = (root / ref["audio"]).resolve()
        try:
            if sf.info(path).frames <= 0:
                raise ValueError
            digest = sha256_file(path)
        except (OSError, RuntimeError, ValueError):
            raise ProjectError.refused(t("The saved voice recording cannot be read.", "无法读取已保存的参考录音。")) from None
        return cls(key, engine.bank_name, ref["id"], path, ref.get("text") or "", digest, rights)

    def verify(self, studio, project, t):
        if self != self.lookup(studio, project, self.name, t):
            raise ProjectError(t("The selected voice or permission changed. Preview again.", "声音或使用授权已更改，请重新预览。"))

    def bind(self, step, plugin, t):
        if (step["op"] != "speak/1" or not voice_audition.supports_audition(plugin)
                or plugin.manifest.op("speak/1").voice.refs_min > 1
                or (plugin.manifest.op("speak/1").voice.needs_text and not self.transcript.strip())):
            raise ProjectError.refused(t("Choose a local model compatible with this reference.", "请选择兼容此参考录音的本机模型。"))
        step["args"]["voice"] = {"name": self.name, "refs": [{"audio": str(self.path), "text": self.transcript}]}

    def annotate(self, clip, t):
        voice = clip.payload.get("voice") or {}
        refs = voice.get("refs") or []
        if len(refs) != 1 or refs[0].get("audio") != self.digest:
            raise ProjectError.refused(t("The rendered reference does not match the selected actor.", "合成所用参考音频与所选声音不匹配。"))
        voice.update(name=self.name, bank=self.bank, ref_id=self.ref)


@dataclass(frozen=True)
class SelectedActor:
    """A user-selected excerpt. Never interpret an agent-supplied string as a path or artifact key."""
    item: Attachment

    @property
    def name(self):
        return self.item.voice or self.item.name

    def verify(self, studio, project, t):
        from kakapo.studio.reference_api import resolve_selection

        item = self.item
        if project.policy != "personal" or project.remote or (item.selected_project and item.selected_project != project.id):
            raise ProjectError.refused(t("Select the reference in a local personal project.", "请在本地个人项目中选择参考音频。"))
        store = studio.workflow.plans.store
        if item.bank and banks.rights(store.workspace, item.bank, [item.voice])[item.voice]["basis"] != item.basis:
            raise ProjectError(t("The voice permission changed. Select it again.", "声音授权已更改，请重新选择。"))
        try:
            key = resolve_selection(store.workspace, item.selected_project, item.selected_source, item.source_start_s, item.source_end_s)
            if key != item.digest or sha256_file(store.artifacts.path(key)) != item.digest:
                raise ValueError
        except (OSError, ValueError, RuntimeError):
            raise ProjectError(t("The selected voice changed. Select it again.", "所选声音已更改，请重新选择。")) from None

    def bind(self, step, plugin, t):
        voice = plugin.manifest.op(step["op"]).voice
        from kakapo.runtime.voice_reference import validate_ranges

        try:
            validate_ranges(plugin, step["op"], [self.item.duration_s])
        except ValueError as exc:
            raise ProjectError.refused(str(exc)) from None
        if ((step["op"] == "speak/1" and (not voice or "clone" not in voice.modes))
                or (voice and voice.needs_text and not self.item.transcript.strip())):
            raise ProjectError.refused(t("Choose a model compatible with the reference and its transcript.", "请选择支持该参考音频及其文本的模型。"))
        step["args"]["voice"] = {"refs": [{"audio": self.item.digest, "text": self.item.transcript}]}

    def annotate(self, clip, t):
        voice = clip.payload.get("voice") or {}
        refs = voice.get("refs") or []
        if len(refs) != 1 or refs[0].get("audio") != self.item.digest:
            raise ProjectError.refused(t("The rendered reference changed.", "合成所用的参考录音已更改。"))
        if self.item.bank:
            voice.update(name=self.item.voice, bank=self.item.bank, ref_id=self.item.ref_id)


def require_automatic(plugin, t):
    op = plugin.manifest.op("speak/1") if getattr(plugin, "manifest", None) else None
    if op and op.voice and op.voice.refs_min > 0 and set(op.voice.modes) == {"clone"}:
        raise ProjectError(t(f"{plugin.name} needs a reference. Name a saved voice before the line or batch.",
                             f"{plugin.name} 需要参考音频，请在台词或整组台词前指定声音库中的声音。"))
