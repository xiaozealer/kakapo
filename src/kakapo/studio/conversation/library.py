"""Global actions use the same catalogues, licence checks and chapter export as the manual controls."""
from __future__ import annotations

import json
import time
from pathlib import Path

from fastapi.responses import JSONResponse

from kakapo import audio_review, book_project
from kakapo.project.model import ProjectError
from kakapo.studio import books_api, chapter_strip, projects_api, voice_audition, voices_api
from kakapo.studio.assistant_book_edit import Bound
from kakapo.studio.book_scope import Scope
from kakapo.studio.chapter_review import stamp
from kakapo.studio.language_request import LANGS, find_lang, lang_code
from kakapo.studio.voice_jobs import design_languages
from kakapo.tts import banks

from . import recording_export, subtitle_export
from .context import link
from .director import conversing, selected
from .preview import verify, verify_media
from .review import report_lines

# A model role, the selection argument that sets it and its entry in the models summary.
ROLES = dict(speech=("speech", "speech"), director=("folder", "llm"), assistant=("assistant", "assistant"),
             reviewer=("reviewer", "reviewer"))


def models(studio, t):
    """The current model assignments. Switching is the typed switch_model tool."""
    ex = studio.workflow.plans
    ex.refresh()
    current = selected()
    info = studio.models()
    ready = ex.ready()
    names = [p.name for p in ex.registry.plugins() if p.id in ready]
    detail = t("Director", "导演") + f" · {current or '—'}\n" + t("Speech", "语音") + f" · {info['speech']['current']}"
    if conversing() != current:
        detail += "\n" + t("Assistant", "助手") + f" · {conversing()}"
    return dict(action="models", title=t("Local models", "本机模型"), detail=detail, details=sorted(set(names)),
                links=[link(t, "models")])


def model_change(studio, info, key, entry, t):
    title, links = t("Local models", "本机模型"), [link(t, "models")]
    field = next(entry for role, entry in ROLES.values() if role == key)
    before = info[field]["current"]
    follows = info[field].get("follows", False)
    restore = "" if follows else before
    name = t("Follow Director", "跟随导演模型") if follows else (Path(before).name if before else "—")

    def change(old, new, target):
        if studio.models()[field]["current"] != old:
            raise ProjectError(t("The active model changed.", "当前模型已更改。"))
        studio.select_model(**{key: new})
        return dict(action="models", title=title, detail=target, refresh="models", model=selected())

    def apply():
        result = change(before, entry["id"], entry["label"])
        if before or follows:
            result["undo"] = lambda: change(entry["id"], restore, name)
        return result

    return dict(action="models", title=title, detail=f"{name} → {entry['label']}", scope=t("All workspaces", "所有工作区"),
                confirm=t("Switch model", "切换模型"), execute=apply, links=links, effects=["setting"])


def design(studio, project, t, *, name, description, lang=None, commercial=False):
    """Design one new library voice from typed fields. The card shows the name and description."""
    engine = studio.workflow.engine
    heading = dict(action="design-voice", title=t("New voice", "新声音"), links=[link(t, "voices")])
    warning = t("Breeze TTS 2 voice design is for research and noncommercial use.", "Breeze TTS 2 声音设计仅限研究及非商业用途。")
    if commercial or (project and project.policy != "personal"):
        return dict(**heading, detail=warning, warning=t("Choose a voice with documented rights and a suitable model.",
                                                      "请选择有明确使用授权的声音和适用的模型。"))
    name, desc = name.strip(), " ".join(description.split())

    def taken():
        return name.casefold() in {key.casefold() for key in engine.bank}

    if not 1 <= len(name) <= 40 or name.upper() in {"NARRATOR", "OTHER"} or taken():
        return dict(**heading, detail=t("Choose a new voice name of up to 40 characters. Existing voices are protected.",
                                      "请指定一个不超过40个字符的新名称，已有声音不会更改。"))
    lang = lang_code(lang) if lang else find_lang(desc)
    accepted = design_languages()
    if not 4 <= len(desc) <= 400 or (accepted and lang is not None and lang not in accepted):
        names = [LANGS[code] for code in accepted if code in LANGS]
        return dict(**heading, detail=t(f"Use 4–400 characters to describe one voice in {' or '.join(n[0] for n in names) or 'a supported language'}.",
                                      f"请用4至400个字符描述一个{'或'.join(n[1] for n in names) or '支持语言的'}声音。"))
    if not voices_api.breeze_ready():
        heading["links"].append(link(t, "models"))
        return dict(**heading, detail=t("Voice design needs Breeze TTS 2. Check availability in Models.",
                                      "声音设计需要 Breeze TTS 2，请在模型设置中查看可用性。"), warning=warning)
    bank_name = engine.bank_name

    def design():
        if project:
            verify(studio.workflow.plans.store, project)
        if engine.bank_name != bank_name or taken() or not voices_api.breeze_ready():
            raise ProjectError(t("The voice library or model changed. Check the request again.", "声音库或模型已更改，请重新检查。"))
        job = studio.design_voice(voices_api.DesignReq(description=desc, name=name, lang=lang))["job"]
        while (status := studio.voice_status(job))["state"] == "running":
            time.sleep(.2)
        if status["state"] != "done":
            raise ProjectError(t("Voice design failed. Check the Voices panel.", "声音设计失败，请检查声音库。"))
        return dict(**heading, detail=name, refresh="voices")
    return dict(action="design-voice", title=name, detail=desc, links=heading["links"], warning=warning,
                details=[t("Adds one library voice. Casting stays unchanged.", "新增一个声音库音色，角色分配保持不变。")],
                confirm=t("Create voice", "创建声音"), execute=design, effects=["voice"])


def _binding(engine, request, t):
    """Freeze the standing and automatic supporting clips without planning synthesis (which starts a worker)."""
    root = Path(engine.root).resolve()
    plugin = engine.plugin()
    ref = engine.pick_ref(request.voice)
    changed = t("The voice or model changed. Ask to audition it again.", "声音或模型已更改，请重新试听。")
    if (engine.bank_name != request.bank or not ref or ref.get("id") != request.ref_id or
            not voice_audition.supports_audition(plugin) or plugin.id != request.plugin):
        raise ProjectError(changed)
    op = plugin.manifest.op("speak/1")
    _, actual = engine.speech.choose_ref(op, request.voice, request.ref_id)
    if actual is not ref:
        raise ProjectError(changed)
    most = min(op.voice.refs_max, int(engine.ref_clips or 1))
    refs = [ref, *engine.more_refs(ref, most=most)] if most > 1 else [ref]
    clips = []
    for item in refs:
        audio = item.get("audio")
        info = stamp(root, audio)
        if not info or not any(item is r for r in engine.bank[request.voice]):
            raise ProjectError.refused(t("A reference is missing or mismatched.", "参考音频缺失或不匹配。"))
        clips.append((item.get("id"), audio, item.get("text"), info))
    rights = banks.rights(root, engine.bank_name, [request.voice])[request.voice]
    return clips, rights, voice_audition._provenance(engine, request.voice, refs, plugin)


def voice(studio, context, project, t, *, name=None, line=None, check=False, commercial=False):
    """Show one saved voice, or audition a line with it. Every value is a typed argument."""
    if not project and context.get("book") and context.get("chapter"):
        project = studio.workflow.shelf.chapters.find(context["book"], context["chapter"])
    engine = studio.workflow.engine
    bank = engine.bank
    links = [link(t, "voices")]
    # A typed name is used as given, never replaced by the selected voice.
    wanted = context.get("voice") if name is None else name
    matches = [key for key in bank if wanted and key.casefold() == wanted.strip().casefold()]
    voice, text = (matches[0] if len(matches) == 1 else None), line
    if not voice or not bank[voice]:
        return dict(action="voices", title=t("Voice library", "声音库"),
                    detail=t("Choose one voice by its exact name.", "请用完整名称选择一个声音。") if name is not None
                    else t("Available voices", "可用声音"),
                    details=sorted(bank)[:50], links=links)
    ref = engine.pick_ref(voice)
    root = Path(engine.root).resolve()
    if not ref or not stamp(root, ref.get("audio")):
        raise ProjectError.refused(t("Choose a voice with an available reference.", "请使用有可用参考音频的声音。"))
    basis = banks.rights(root, engine.bank_name, [voice])[voice]["basis"]
    labels = {"mine": ("My recording", "本人录音"), "licensed": ("Licensed", "已许可"), "consent": ("Consent", "已同意"),
              "unknown": ("No use statement", "未说明使用依据"), "designed": ("Designed voice", "设计声音")}
    details = [t("Use statement", "使用依据") + " · " + t(*labels[basis])]
    card = dict(action="voice", title=voice, scope=voice, detail=text or ref.get("text") or t("Reference", "参考录音"), details=details,
                audio=[dict(label=t("Reference", "参考录音"), url=studio.url_of(root / ref["audio"]))], links=links)
    if check and not text:
        try:
            signal = audio_review.measure(root / ref["audio"])
        except (OSError, RuntimeError, ValueError):
            signal = {"fault": "unreadable"}
        if signal.get("fault"):
            card["warning"] = t("Silent or damaged reference. Choose another clip.", "参考录音无声或已损坏，请选择其他片段。")
        else:
            details.append(t(f"Reference · {signal['seconds']:.1f} s · peak {signal['peak_db']:.1f} dBFS",
                             f"参考录音 · {signal['seconds']:.1f} 秒 · 峰值 {signal['peak_db']:.1f} dBFS"))
            if signal["clipped_frames"]:
                details.append(t("Possible clipping", "可能存在削波") + f" · {signal['first_clip_s']:.2f} s")
    commercial = commercial or bool(project and project.policy != "personal")
    if commercial or basis in ("unknown", "designed"):
        card.setdefault("warning", t("Check the voice permissions and model terms before commercial use.", "商用前请核实声音授权及模型许可。"))
    if text:
        plugin = engine.plugin()
        if not voice_audition.supports_audition(plugin):
            raise ProjectError.refused(t("Choose a local speech model with voice references.", "请选择支持参考音频的本机语音模型。"))
        if len(text) > 240:
            raise ProjectError.refused(t("Quote up to 240 characters for a test line.", "请提供不超过240个字符的试听句子。"))
        req = voice_audition.AuditionReq(voice=voice, text=text, bank=engine.bank_name, plugin=plugin.id, ref_id=ref["id"])
        bound = _binding(engine, req, t)
        source = bound[-1]
        if source["breeze"] or source["check_models"] or source["basis"] == "unknown":
            card["warning"] = t("This audition is not cleared for commercial use. Review the voice and model terms.",
                                "此试听未确认商用权限，请检查声音和模型许可。")
            if commercial:
                return card

        def audition():
            if project:
                verify(studio.workflow.plans.store, project)
            if _binding(engine, req, t) != bound:
                raise ProjectError(t("The reference or use statement changed. Ask to audition again.", "参考或授权信息已更改，请重新试听。"))
            result = voice_audition.audition(studio.workflow.narration, studio.workflow.plans, req, shelf=studio.workflow.shelf)
            out = dict(action="voice", title=voice, scope=voice, detail=result["text"], details=details + report_lines(result["review"], t),
                       audio=[*card["audio"], dict(label=result["model"], url=result["url"])], report=result["review"])
            if card.get("warning"):
                out["warning"] = card["warning"]
            return out
        card.update(confirm=t("Audition this line", "试听这句"), execute=audition)
    return card


def export(studio, project, message, context, t, *, request):
    """Run one typed export. The export tools fill in the request; the message is not parsed."""
    if project and (project.kind != book_project.KIND or request.ids):
        if not studio.workflow.plans.store.duration_s(project):
            raise ProjectError.refused(t("Import or generate audio first.", "请先导入或生成音频。"))
        if request.fmt in {"srt", "vtt"}:
            return subtitle_export.propose(studio, project, request, t)
        return recording_export.propose(studio, project, request, context, t, projects_api.export_mix)
    if context.get("book") and context.get("chapter"):
        req = Scope.of(context, "export")
        bound = Bound(studio, req)
        if len(bound.chapters) != 1:
            raise ProjectError.refused(t("I can export one chapter as MP3. Use the book job for all chapters.", "助手支持单章 MP3 导出。全书请使用书籍任务。"))
        mix = "narration" if request.narration else "current"
        chapter = bound.shelf.chapter(bound.book, bound.chapters[0].n)
        scope = (bound.book["title"] or t("My chapters", "我的章节")) + " · " + (chapter["title"] or str(chapter["n"]))
        detail = (t("Narration only", "仅人声") if mix == "narration" else t("Current mix", "当前混音")) + " · MP3"

        @bound.guard
        def validate():
            bound.check()
            saved = bound.chapters[0]
            sources = {c.take for c in saved.clips if c.take}
            if mix == "current" and not book_project.narration_track(saved.project).solo:
                backing = chapter_strip.bed(saved.project, bound.store)
                sources.update(c.take for c in backing.clips.values() if c.take)
            verify_media(bound.store, sources, t)

        def write():
            validate()
            return studio.export_chapter(bound.bid, bound.chapters[0].n, books_api.OwnExportReq(mix=mix))
    else:
        return dict(action="exports", title=t("Exports", "导出"), detail=t("Select a project or chapter to export.", "请选择项目或章节再导出。"), links=[link(t, "exports")])

    def run():
        result = write()
        if isinstance(result, JSONResponse):
            raise ProjectError(json.loads(result.body)["detail"])
        return dict(action="export", title=t("Exported", "已导出"), detail=detail, refresh="exports",
                    audio=[dict(label=detail, url=result["url"])], links=[link(t, "exports")])
    return dict(action="export", title=t("Export audio", "导出音频"), detail=detail, scope=scope,
                confirm=t("Export", "导出"), execute=run, effects=["export"])
