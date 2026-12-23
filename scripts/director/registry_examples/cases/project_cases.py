"""Original bilingual project, recording and export requests on disposable Studio fixtures.

File grants, job cancellation, rendering and destructive confirmations stay with
the editor. The examples end at the proposal, including for the held-out split.
"""

import json
from pathlib import Path

from kakapo import exports
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_conversation import desk as desk
from tests.test_delivery_ops import install_chapter_export
from tests.test_history_ops import CTX, audio
from tests.test_history_ops import history as history
from tests.test_projects_api import wav_bytes
from tests.test_recording_actions import speech as speech
from tests.test_template_actions import personal as personal


def timeline(desk, **extra):
    return dict(workspace="timeline", project=desk.p.id, **extra)


def _preview(card):
    assert card["action"] == "plan" and card.get("token") and not card.get("undo")


def _native(card):
    target = {"edit_line_phrase": "line_phrase_handoff", "open_export": "export_handoff"}
    assert card["command"] == target.get(card["action"], "project_handoff")
    assert isinstance(card.get("commandArgs"), dict)
    assert not card.get("token") and not card.get("undo")


def _licence(card):
    assert card["action"] == "project_licenses" and card.get("details") and not card.get("token")


def _delivery(card):
    assert card["action"] in {"export", "reexport_chapter", "delete_export", "rename_export"}
    assert card.get("token") and not card.get("undo")


def test_project_files(record, desk):
    project = timeline(desk)
    # The chosen-only archive and full backup must have different content.
    alternate = desk.store.artifacts.put_bytes(wav_bytes(5, sr=24000, ch=2, freq=376, amp=.05), "wav")
    _, clip = desk.store.add_take(desk.p.id, "c2", alternate, choose=False)
    assert alternate in clip.takes and alternate != clip.take
    desk.store.rename(desk.p.id, "Late rehearsal")
    record(project, 1, dict(op="delete_project", name="Late rehearsal"),
           en="I'd like to delete the project Late rehearsal. Show me the removal details before I decide.",
           zh="想删除 Late rehearsal 这个项目，请先让我核对会删掉哪些内容。", verify=_native)
    record(project, 2, dict(op="save_project_archive", takes="chosen"),
           en="Prepare a portable project copy with just the takes I'm using. I'll handle saving the file.",
           zh="想把项目带到另一台机器上，只打包正在使用的录音版本，我来保存文件。", verify=_native)
    record(dict(workspace="studio"), 3, dict(op="open_project_file"),
           en="I have a Studio project archive on this machine. Let me pick it to open as a new project.",
           zh="我这台电脑上有个工作室项目归档，调出选取窗口，让我作为新项目打开。", verify=_native)
    desk.store.rename(desk.p.id, "旧试播")
    record(project, 1, dict(op="delete_project", name="旧试播"),
           en="Please bring up the deletion confirmation for the 旧试播 project.",
           zh="请调出项目「旧试播」的删除确认窗口。", split="eval", verify=_native)
    record(timeline(desk, clip="c2"), 2, dict(op="save_project_archive", takes="all"),
           en="I want a backup of the entire project, including the alternate takes. Prepare it for download.",
           zh="给整个项目做个备份，没选中的备选录音也要打包，准备好让我下载。", split="eval", verify=_native)
    record(project, 3, dict(op="open_project_file"),
           en="A colleague gave me a .vsproj file. Open the file chooser so I can import a separate copy.",
           zh="同事给我发了一个 .vsproj 文件，打开文件选择器，我想把它单独导入。", split="eval", verify=_native)


def test_template_cues(record, personal):
    _, chapter, _ = personal
    record(chapter, 17, dict(op="generate_template_layers", number=2),
           en="Prepare just cue 2 from the pending template list. Leave the other cue for later.",
           zh="模板里待制作的音层只处理第 2 个，其余留到以后。", verify=_preview)
    record(chapter, 17, dict(op="generate_template_layers"),
           en="Can I audition all the remaining template sounds together at their saved positions?",
           zh="我想按模板里保存的位置，一起试听这章还没做完的所有音效。", split="eval", verify=_preview)


def test_media_and_project_discovery(record, desk, sfx):
    project, selected = timeline(desk), timeline(desk, clip="c2")
    record(project, 18, dict(op="import_media", track="Theme", start_s=7.5),
           en="Let me pick an audio file to insert at 7.5 seconds on the Theme track.",
           zh="我来选择音频文件，放到 Theme 轨道的 7.5 秒处。", verify=_native)
    record(selected, 18, dict(op="import_media"),
           en="I have a local recording to put on a fresh track. Open the file picker for me.",
           zh="我想把本地的一段录音放到新音轨上，打开文件选择器让我挑。", split="eval", verify=_native)
    record(project, 19, dict(op="list_add_clip_actions"),
           en="What kinds of clips could I add to this timeline with the tools I have?",
           zh="用目前可用的工具，我能往这条时间线上添加哪些类型的片段？", verify=_native)
    record(selected, 19, dict(op="list_add_clip_actions"),
           en="Show me the options for bringing another layer into this arrangement before I choose one.",
           zh="这段编排还想加一层声音，先看看可以用哪些添加方式。", split="eval", verify=_native)
    record(selected, 20, dict(op="list_project_actions"),
           en="What's available in the project menu while this clip is selected?",
           zh="现在选中了一个片段，项目菜单里都有哪些操作？", verify=_native)
    record(project, 20, dict(op="list_project_actions"),
           en="Walk me through the actions that apply to the project as a whole.",
           zh="我想了解一下，针对整个项目可以做哪些操作？", split="eval", verify=_native)
    record(project, 21, dict(op="project_licenses"),
           en="Before I publish this mix, check the project for any licence restrictions.",
           zh="发布混音之前，帮我检查一下这个项目有哪些使用许可限制。", verify=_licence)
    record(selected, 21, dict(op="project_licenses"),
           en="Which models contributed to this project, and what do their licences allow?",
           zh="整个项目用到了哪些模型？它们的授权允许哪些用途？", split="eval", verify=_licence)


def test_speech_takes_and_phrases(record, desk, speech):
    # The recording fixture changes the script. Drop the earlier interview
    # transcript so the model sees the same words that the phrase editor uses.
    source = desk.p.clip("c1")
    source.checks.pop("transcript", None)
    desk.store.save(desk.p)
    record(speech, 22, dict(op="regenerate_speech"),
           en="Can I audition a fresh reading of the saved script for this clip?",
           zh="照着保存的台词给选中的语音片段再录一版，先让我试听再决定是否切换。", verify=_preview)
    record(speech, 26, dict(op="edit_clip_phrase", phrase="softly", replacement="gently"),
           en="In this recording, change the word “softly” to “gently”. I'd like to compare takes.",
           zh="这段录音里的“softly”改成“gently”，先让我对比一下新版本。", verify=_preview)
    source.payload["text"] = "回声落在长廊尽头。"
    source.payload["lang"] = "zh"
    desk.store.save(desk.p)
    record(speech, 26, dict(op="edit_clip_phrase", phrase="长廊尽头", rate=0.85),
           en="Slow down only “长廊尽头” in the selected take to 85% of its original speed.",
           zh="选中的录音里，只有“长廊尽头”这几个字放慢到原来语速的 85%。", split="eval", verify=_preview)
    _, pending = desk.store.add_clip(desk.p.id, "t1", [], kind="speech", start_s=8, status="pending",
                                     payload=dict(text="有人在楼上。", lang="zh"))
    record(timeline(desk, clip=pending.id), 22, dict(op="regenerate_speech"),
           en="The selected speech clip still has no audio. Prepare its first take using the words already there.",
           zh="选中的语音片段还是空的，按已有台词给它生成第一版试听。", split="eval", verify=_preview)


def test_project_job_controls(record, desk):
    current = timeline(desk)
    record(current, 23, "ui.open_project_job", busy=True,
           en="Show me the progress of the task running in this project.",
           zh="让我看看这个项目当前任务的进度。")
    record(current, 23, "ui.cancel_project_job", busy=True,
           en="I started the wrong task on this timeline. Bring up the stop confirmation for it.",
           zh="这条时间线上的任务开错了，帮我调出停止当前任务的确认框。")
    record(current, 23, "ui.open_project_job", busy=True, split="eval",
           en="Let me check which step is running. Leave the task going.",
           zh="让我看看任务现在做到哪一步了，保持运行。")
    record(current, 23, "ui.cancel_project_job", busy=True,
           en="I'd like to stop the running project task. Ask me to confirm before stopping it.",
           zh="想停掉项目里正在运行的任务，实际停止前请先让我确认。", split="eval")


def test_recording_starters(record, desk, sfx):
    selected = timeline(desk, clip="c1")
    record(selected, 24, dict(op="enhance/1"),
           en="Could you prepare a cleanup pass for this recording to reduce room echo and hiss?",
           zh="帮我给选中录音准备一个清理方案，减轻房间回声和嘶嘶声。", verify=_preview)
    record(selected, 24, dict(op="separate/1"),
           en="Split the interview and its backing music into two tracks so I can listen to each.",
           zh="把采访人声和下面的配乐拆成两条轨道，我想分开听。", verify=_preview)
    record(selected, 24, dict(op="enhance/1"),
           en="Preview a cleaner version of this take with less room noise. Keep the original.",
           zh="想试听一下减轻室内杂音后的版本，原来的录音也留着。", split="eval", verify=_preview)
    record(selected, 24, dict(op="separate/1"),
           en="I'd like to audition the voice and the music from this clip on separate tracks.",
           zh="想把这个片段里的人声和音乐拆到不同的音轨上试听。", split="eval", verify=_preview)


def test_chapter_phrase_editing(record, studio):
    record(dict(studio.context, line=4), 25, dict(op="edit_line_phrase", phrase="open", replacement="unlock"),
           en="In this line, substitute “unlock” for “open”. Show the edit before rendering.",
           zh="把这句录音里的“open”换成“unlock”，生成前让我看看修改的地方。", verify=_native)
    record(dict(studio.context, chapter=2, line=3), 25,
           dict(op="edit_line_phrase", phrase="deserted", semitones=-5),
           en="In this line's recording, lower the pitch of “deserted” by five semitones.",
           zh="这句录音里，把“deserted”这个词的音高降低五个半音。", split="eval", verify=_native)


def test_project_mix_delivery(record, desk):
    record(timeline(desk), 54, dict(op="export", target="mix", format="wav", channels=1),
           en="Could you export the full project mix as a mono WAV file?",
           zh="请把整个项目混音导出成单声道 WAV 文件。", verify=_delivery)
    record(timeline(desk, clip="c3"), 54, dict(op="export", target="mix", format="mp3", channels=2),
           en="Export the entire mix in stereo MP3 format for me.",
           zh="帮我把完整混音导出为立体声 MP3 格式。", split="eval", verify=_delivery)


def test_saved_exports(record, desk, history):
    side = Path(history.kept) / ("Overnight.wav" + exports.SIDE)
    side.write_text(json.dumps({"project": desk.p.id, "file": "Overnight.wav"}), encoding="utf-8")
    record(CTX, 55, dict(op="open_export", mode="source", title="Overnight"),
           en="Take me back to the source project for the saved mix called Overnight.",
           zh="帮我回到已导出混音 Overnight 对应的源项目。", verify=_native)
    record(CTX, 55, dict(op="open_export", mode="reveal", number=1),
           en="Show export number 1 in its folder so I can see where the file is.",
           zh="在文件夹中显示导出列表的第 1 项，我想看看它存在哪儿。", split="eval", verify=_native)
    record(CTX, 57, dict(op="rename_export", title="雨后", new_title="清晨初晴"),
           en="I'd like to rename the saved export 雨后 to 清晨初晴. Show me the change first.",
           zh="我想把导出文件「雨后」重命名为「清晨初晴」，先给我看一下改名结果。", verify=_delivery)
    record(CTX, 57, dict(op="rename_export", number=2, new_title="Overnight Radio Edit"),
           en="Prepare a new title for export 2, Overnight Radio Edit. Keep the linked project name as it is.",
           zh="请把第 2 个导出文件改名为 Overnight Radio Edit，关联的项目名称保持不变。", split="eval", verify=_delivery)
    record(CTX, 58, dict(op="delete_export", number=1),
           en="I'm considering deleting export 1. Show me which file that would remove before I decide.",
           zh="我打算删除导出记录里的第 1 项，先让我核对一下会移除哪个文件。", verify=_delivery)
    record(CTX, 58, dict(op="delete_export", title="Overnight"),
           en="Prepare to remove just the saved mix Overnight. Keep the source project and wait for my confirmation.",
           zh="只删除已导出的混音 Overnight，保留源项目，等我确认后再动手。", split="eval", verify=_delivery)


def test_stale_chapter_exports(record, desk, studio, history):
    install_chapter_export(studio, desk)
    folder = Path(history.root) / "studio/books" / studio.context["book"] / "export"
    for n, title in ((1, "Tide Chart"), (2, "归帆")):
        audio(folder, f"{n:03d} {title}.mp3", stamp=100 + n)
        (folder / f".{n}.json").write_text(json.dumps({"files": ["old.wav"]}), encoding="utf-8")
    record(CTX, 56, dict(op="reexport_chapter", title="Tide Chart"),
           en="The chapter MP3 named Tide Chart is outdated. Prepare a replacement from the latest mix.",
           zh="Tide Chart 这份章节 MP3 过期了，准备按最新的章节混音重新导出。", verify=_delivery)
    record(CTX, 56, dict(op="reexport_chapter", number=1),
           en="Export 1 predates my narration changes. Show me what would be replaced if I re-exported it.",
           zh="第 1 个导出文件还是旁白修改前的版本。再导出一次会替换哪份文件？", split="eval", verify=_delivery)
