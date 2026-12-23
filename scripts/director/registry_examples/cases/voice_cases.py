"""Original bilingual requests for casting, voice banks and local model controls.

All media comes from disposable tone fixtures. The registry prepares proposals
only. Neither the examples nor the fixtures confirm a proposal or open a picker.
"""
from pathlib import Path

from kakapo.runtime import setup
from kakapo.services.speak import SpeakService
from kakapo.studio import voices_api
from kakapo.tts import banks
from tests.conftest import optional_speech_catalogue as optional_speech_catalogue
from tests.test_assistant_books import studio as studio
from tests.test_conversation import desk as desk
from tests.test_library_ops import bank as bank
from tests.test_model_catalog_ops import models as models
from tests.test_model_control_ops import controls as controls
from tests.test_voice_control_ops import chapter as chapter

STUDIO = {"workspace": "studio"}
VOICES = {"workspace": "voices"}


def test_casting(record, desk, chapter):
    later = dict(chapter, chapter=2)
    record(chapter, 35, dict(op="casting_pool", mode="only", voices=["Maya", "Guest"]),
           en="For future casting, limit the shortlist to Maya and Guest. Keep the current cast.",
           zh="以后自动选角只从 Maya 和 Guest 里挑，现有的配音分配照旧。")
    record(later, 35, dict(op="casting_pool", mode="all"),
           en="Let automatic casting consider every eligible voice again.",
           zh="把自动选角的范围恢复到所有符合条件的音色。", split="eval")
    record(chapter, 35, dict(op="casting_pool", mode="include", voices=["Guest"]),
           en="Add Guest to the voices available for casting alongside the current choices.",
           zh="自动选角时也可以用 Guest，原来的候选人都留着。")
    record(dict(later, castPool=["Sam", "Maya"]), 35, dict(op="casting_pool", mode="exclude", voices=["Maya"]),
           en="Take Maya out of the automatic casting pool for a while.",
           zh="自动选角暂时跳过 Maya，音色库里照常保留。", split="eval")
    record(chapter, 36, dict(op="recast_speakers", mode="missing"),
           en="Who's still missing a voice in this chapter? Suggest actors just for those parts.",
           zh="这章还有哪些角色没配音？只给这些角色推荐人选。")
    record(later, 36, dict(op="recast_speakers", mode="everyone"),
           en="Suggest a fresh cast for everyone in this chapter, even the parts I've already assigned.",
           zh="本章所有角色都重新选一遍配音，已经分配过的也算，先给我看方案。", split="eval")


def test_voice_sources(record, desk, bank):
    sam = dict(VOICES, voice="Sam")
    maya = dict(VOICES, voice="Maya")
    record(VOICES, 37, dict(op="capture_voice", source="record", name="Lark"),
           en="Set up the mic for a new voice called Lark. I'll start the recording when I'm ready.",
           zh="我想录一个叫 Lark 的新音色，先打开录音界面，等我自己按开始。")
    record(maya, 37, dict(op="capture_voice", source="record", append=True),
           en="I have a quieter room now. Get the recorder ready so I can add another sample to this voice.",
           zh="现在屋里安静了，我想给选中的音色补录一段，帮我调出录音界面。", split="eval")
    record(sam, 38, dict(op="capture_voice", source="files", append=True),
           en="I'd like to add some reference takes to the selected voice. Let me pick them from disk.",
           zh="给选中的音色追加几段参考录音，文件由我来选。")
    record(STUDIO, 38, dict(op="capture_voice", source="files", name="青禾"),
           en="Create a voice named 青禾 from recordings I'll choose on this computer.",
           zh="用本机已有的录音新建音色「青禾」，让我自己挑文件。", split="eval")
    record(STUDIO, 39, dict(op="inspect_voice_bank"),
           en="Who's the narrator in the active bank, and how many samples does each voice have?",
           zh="当前音色库的旁白是谁？每个音色各有几条参考录音？")
    record(sam, 39, dict(op="inspect_voice_bank"),
           en="Check the voice library for any ongoing or unfinished extractions.",
           zh="看看音色库有没有正在提取或者上次没做完的任务。", split="eval")
    record(sam, 46, dict(op="remove_voice"),
           en="Show me what would be lost if I removed this voice. Wait for my decision.",
           zh="我想移除选中的音色，先告诉我会删掉哪些内容，等我确认。")
    record(maya, 46, dict(op="remove_voice", voice="Maya"),
           en="Prepare to remove Maya alone from this bank. Ask me again before anything is deleted.",
           zh="只从这个库里移除 Maya，真正删除前再问我一次。", split="eval")


def test_bank_files(record, desk, bank):
    record(STUDIO, 40, dict(op="bank_archive", mode="import"),
           en="I have a saved voice bank. Let me choose its archive to bring it into Studio.",
           zh="我手上有一份音色库备份，打开导入窗口让我选。")
    record(dict(VOICES, voice="Sam"), 40, dict(op="bank_archive", mode="import"),
           en="I moved a whole voice collection over from my laptop. Open the bank importer so I can locate it.",
           zh="我从笔记本拷来了一整套音色，想作为一个库导入，文件我来找。", split="eval")
    record(VOICES, 41, dict(op="bank_archive", mode="save"),
           en="I'd like a backup of the whole active voice bank. Let me choose where the copy goes.",
           zh="帮我备份当前整个音色库，保存位置我来选。")
    record(STUDIO, 41, dict(op="bank_archive", mode="save"),
           en="Prepare a portable copy of this voice collection with its recordings and usage statements for me to save.",
           zh="把这套音色连同录音和使用声明打包成一份副本，交给我保存。", split="eval")
    record(STUDIO, 43, dict(op="build_voice_bank", name="Panel"),
           en="Help me extract a new voice bank called Panel from interviews. I'll choose the recordings and review permissions.",
           zh="想把访谈里不同人的声音提取到新库 Panel，录音和授权我会自己核对。")
    record(VOICES, 43, dict(op="build_voice_bank", name="排练组"),
           en="Set up a separate bank named 排练组 by extracting the speakers from rehearsal audio. Let me select the sources first.",
           zh="把排练录音里的说话人分离出来，单独建个叫「排练组」的音色库，我先挑素材。", split="eval")


def _empty_bank(engine, name):
    banks.create(engine.root, name)
    engine.use_bank(name)
    banks.set_active(engine.root, name)


def test_empty_banks(record, desk, bank, monkeypatch):
    _empty_bank(bank, "Rehearsals")
    record(STUDIO, 42, dict(op="delete_bank", name="Rehearsals"),
           en="Show me the removal details for the Rehearsals voice bank. I'll decide whether to proceed.",
           zh="我在考虑删除 Rehearsals 音色库，先让我看一下会移除什么。")
    monkeypatch.setattr(voices_api, "starter_view", lambda engine: dict(ready=True, model="Breeze TTS 2", need=None))
    record(VOICES, 45, dict(op="starter_voices"),
           en="Could we populate this empty bank with the three synthetic starter voices? Let me review that first.",
           zh="想用三个合成的入门音色填充这个空库，生成前先让我看一下。")
    _empty_bank(bank, "旧试音")
    record(VOICES, 42, dict(op="delete_bank", name="旧试音"),
           en="I'd like to delete the entire 旧试音 bank. Ask for confirmation before removing its contents.",
           zh="准备删掉整个「旧试音」库，动手前请再让我确认一次。", split="eval")
    monkeypatch.setattr(voices_api, "starter_view", lambda engine: dict(
        ready=False, model=None, need=dict(name="VoxCPM2", download_mb=2400)))
    record(STUDIO, 45, dict(op="starter_voices"),
           en="I have no recordings yet. Help me get the starter voices and check with me about any required setup.",
           zh="我还没有录音，想先用自带的入门音色。要是得装模型，先问我。", split="eval")


def test_extraction_jobs(record, desk, bank):
    jobs = desk.service.workflow.voice_jobs
    jobs.bank = dict(name="Choir", state="running", started=1.0)
    record(STUDIO, 44, dict(op="voice_extraction", mode="stop"),
           en="I need the speech engine back. Ask me before stopping the current voice extraction and keep its progress.",
           zh="我要继续做语音合成了，准备停下当前的音色提取，保留进度，停之前跟我确认。")
    jobs.bank = dict(state="cancelled")
    for name in ("试播", "Outtakes"):
        (Path(bank.root) / "studio/builds" / name).mkdir(parents=True)
    record(VOICES, 44, dict(op="voice_extraction", mode="resume", name="试播"),
           en="Pick up the unfinished 试播 voice extraction where it left off once I confirm.",
           zh="等我确认后，从上次中断的地方继续提取「试播」音色库。", split="eval")
    record(STUDIO, 44, dict(op="voice_extraction", mode="discard", name="Outtakes"),
           en="Show what I'd lose by discarding the unfinished Outtakes extraction. Wait for my confirmation.",
           zh="想丢弃没完成的 Outtakes 提取任务，先说明后果，最后由我来决定。", split="eval")


def test_model_inspection(record, desk, controls):
    selection = dict(workspace="timeline", project=desk.p.id, clip="c1")
    record(STUDIO, 47, dict(op="model_activity"),
           en="Is speech generation still running? Show me how far it has got.",
           zh="语音生成还在跑吗？我想看看现在的进度。")
    record(selection, 47, dict(op="model_activity"),
           en="Before I try a new take, check the speech worker's memory use and whether the Director is loaded.",
           zh="再录一版之前，帮我看看语音模型占了多少显存，导演模型有没有加载。", split="eval")
    record(selection, 48, dict(op="model_settings"),
           en="Which speech and Director models are selected, and what are my current generation defaults?",
           zh="现在用的语音模型和导演模型分别是什么？也让我看看默认的语音生成设置。")
    record(STUDIO, 48, dict(op="model_settings", task="sfx"),
           en="Take me to the sound effects section of my local model settings.",
           zh="帮我打开本机模型设置里负责音效的那一栏。", split="eval")
    record(STUDIO, 53, dict(op="direction_mode"),
           en="How does the current speech engine take acting direction?",
           zh="现在这款语音模型是怎么接收表演指导的？")
    record(selection, 53, dict(op="direction_mode", mode="clips"),
           en="Check whether the active narrator can follow a delivery clip. Leave the model selection alone.",
           zh="查查当前的旁白模型能不能模仿参考片段的语气，保持现有模型不变。", split="eval")


def test_discover_models(record, desk, controls):
    record(STUDIO, 49, dict(op="online_model_search", task="sfx", query="foley"),
           en="Draft a Hugging Face search for effects models using “foley”. Let me review the query before sending it.",
           zh="我想在 Hugging Face 找音效模型，先把关键词 foley 填好，等我自己发起搜索。")
    record(VOICES, 49, dict(op="online_model_search", task="speech"),
           en="Open the online speech model finder. I'll supply the search terms and run the search.",
           zh="打开在线语音模型搜索窗口，关键词我自己填，也由我来发起搜索。", split="eval")
    record(STUDIO, 51, dict(op="add_plugin", source="folder"),
           en="I have an unpacked plugin. Let me select its folder and inspect the manifest before adding it.",
           zh="我的插件已经解压了，让我选目录，先核对插件清单再决定要不要添加。")
    record(VOICES, 51, dict(op="add_plugin", source="zip"),
           en="Can I review a local plugin ZIP before installing anything? I'll pick the archive.",
           zh="我想先检查一下本机的插件 ZIP 包，文件由我来选，是否安装稍后再定。", split="eval")


def test_model_lifecycle(record, desk, controls, monkeypatch):
    # A local manifest inventory with synthetic download state. The fixture
    # forbids actual installation and external licence retrieval.
    installed = False

    def status(plugin, workspace, **kwargs):
        return dict(installed=installed, ready=installed, environment=dict(makes=True), download_mb=185.0)

    monkeypatch.setattr(setup, "state", status)
    record(VOICES, 49, dict(op="model_setup", mode="setup", model="VoxCPM2"),
           en="Walk me through installing VoxCPM2. I want to see the download size before I decide.",
           zh="想装 VoxCPM2，先让我看看要下载多大，再决定是否继续。")
    record(STUDIO, 49, dict(op="model_setup", mode="setup", model="DeepFilterNet 3"),
           en="Prepare local setup for DeepFilterNet 3 so I can check the licence before the download.",
           zh="帮我准备在本机安装 DeepFilterNet 3，开始下载前我要先看授权条款。", split="eval")
    controls["job"] = "synthetic"
    record(STUDIO, 52, dict(op="model_setup", mode="stop", model="Qwen3-ASR 1.7B"),
           en="The Qwen3-ASR 1.7B installation is still running. Ask me to confirm stopping just that job.",
           zh="Qwen3-ASR 1.7B 还在安装，准备只停这一项，先跟我确认。")
    controls["job"] = None
    installed = True
    record(VOICES, 52, dict(op="model_setup", mode="remove", model="CosyVoice3 0.5B"),
           en="I'd like to free space by removing the local CosyVoice3 0.5B weights. Let me confirm before deletion.",
           zh="想删掉本机的 CosyVoice3 0.5B 权重腾点空间，先让我确认后再删。", split="eval")


def test_model_auditions(record, desk, bank, models):
    # The selected actor references a generated tone. A real local manifest
    # supplies the available controls without constructing a model worker.
    bank.speech = SpeakService(bank, registry=models)
    bank.plugin = bank.speech.find
    bank.ref_clips = 1
    record(dict(VOICES, voice="Sam"), 50, dict(op="preview_narration", text="The tide will turn before dawn."),
           en="Try the current narration model on this voice with the line “The tide will turn before dawn.”",
           zh="让当前朗读模型用选中的音色试读这句英文：“The tide will turn before dawn.”")
    record(STUDIO, 50, dict(op="preview_narration", voice="Maya", text="屋顶的积雪融化了吗？"),
           en="Give me a Mandarin test reading of “屋顶的积雪融化了吗？” with Maya on the active speech model.",
           zh="用当前语音模型和 Maya 的音色试读一句：“屋顶的积雪融化了吗？”", split="eval")


def test_compatible_direction_switches(record, desk, controls):
    record(STUDIO, 53, dict(op="switch_model", role="speech", model="IndexTTS 2.0", direction="clips"),
           en="I need delivery from reference clips. Propose switching the speech model to IndexTTS 2.0.",
           zh="我想用参考片段来指导语气，帮我预览一下把语音模型切到 IndexTTS 2.0 的变更。")
    record(VOICES, 53, dict(op="switch_model", role="speech", model="Voice two", direction="words"),
           en="Switch narration to Voice two if it supports written acting notes. Show me the change first.",
           zh="如果 Voice two 支持文字表演提示，就把朗读模型换成它，先让我看一下变更。", split="eval")
