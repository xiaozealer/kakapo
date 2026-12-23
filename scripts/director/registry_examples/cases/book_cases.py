"""Original paired requests on disposable manuscripts, tone recordings and scene tracks."""

from tests.test_assistant_books import studio as studio
from tests.test_chapter_queue_ops import fresh as fresh
from tests.test_conversation import desk as desk
from tests.test_manuscript_ops import split as split
from tests.test_production_ops import book as book
from tests.test_production_ops import own as own
from tests.test_production_ops import scene as scene


def _handoff(command, **expected):
    """A model may propose the native step but cannot finish it on the user's behalf."""
    def verify(card):
        assert card["command"] == command and not card.get("token")
        values = card.get("commandArgs") or card
        for key, value in expected.items():
            assert values[key] == value
    return verify


def test_personal_chapter_removal(record, desk, studio, own):
    record(own, 4, dict(op="delete_personal_chapter"),
           verify=_handoff("confirm_book_removal"),
           en="I'm thinking of deleting this personal chapter. Show me what goes with it before I decide.",
           zh="我想删掉这个个人章节。先看看会一起删掉哪些内容，我再决定。")
    shelf = studio.workflow.shelf
    n = shelf.own_add()
    shelf.own_text(n, "一次没用上的开场白。")
    record(dict(own, chapter=n), 4, dict(op="delete_personal_chapter"),
           verify=_handoff("confirm_book_removal"),
           en="Bring up the deletion prompt just for this unused draft. Keep my other chapters.",
           zh="这篇草稿没用上，调出它的删除确认框就好。别动我的其他章节。",
           split="eval")


def test_choose_manuscript(record, desk, own):
    record(dict(workspace="script"), 5, dict(op="import_manuscript"),
           verify=_handoff("import_book"),
           en="I've got an ebook on this computer. Let me pick it to bring into the library.",
           zh="电脑上有本电子书，我想导入书库。让我自己选文件。")
    record(own, 5, dict(op="import_manuscript"),
           verify=_handoff("import_book"),
           en="Start a separate book from a text file I'll choose. Leave this personal chapter as it is.",
           zh="我想选一个文本文件单独导入成一本书，当前的个人章节保持原样。",
           split="eval")


def test_join_adjacent_chapters(record, desk, studio, fresh):
    record(fresh, 6, dict(op="merge_chapters"),
           en="The importer put a chapter break in the middle of a paragraph. Join this chapter to the one after it.",
           zh="导入时一段话被分到了两章里。把本章和紧接着的下一章合起来。")
    studio.workflow.shelf.update(fresh["book"], chapters=[dict(n=3, include=True)])
    record(dict(fresh, chapter=3), 6, dict(op="merge_chapters"),
           en="The last section belongs at the end of chapter three. Preview them as one chapter under the third title.",
           zh="最后一节其实是第三章的结尾。让我看看合并后的样子，沿用第三章的标题。",
           split="eval")


def test_whole_book_removal(record, desk, book, fresh):
    record(dict(fresh, enhance="book"), 7, dict(op="delete_book"),
           verify=_handoff("confirm_book_removal"),
           en="This whole import is a duplicate. Let me review deleting the book before anything is removed.",
           zh="这本书重复导入了。先让我确认整本书的删除范围，暂时别删。")
    record(dict(book, chapter=2), 7, dict(op="delete_book"),
           verify=_handoff("confirm_book_removal"),
           en="I may remove the entire audiobook, including the recorded chapters. Show the warning and wait for me.",
           zh="我考虑把整本有声书连同已经录好的章节一起删掉。先显示风险提示，等我确认。",
           split="eval")


def test_comparison_history(record, desk, book, fresh):
    record(book, 8, dict(op="comparison_history"),
           en="Which lines in this book have saved take comparisons?",
           zh="这本书里哪些台词保存过不同录音版本的比较记录？")
    record(dict(fresh, chapter=4, enhance="book"), 8, dict(op="comparison_history"),
           en="Before I compare any takes, check whether I've already saved any listening choices for this book.",
           zh="准备开始对比试听了，先帮我查查这本书以前有没有保存过试听选择。",
           split="eval")


def test_source_scope(record, desk, studio, own):
    shelf = studio.workflow.shelf
    shelf.own_text(own["chapter"], "The ferry leaves at 06:10. Bring a coat.")
    record(own, 9, dict(op="edit_chapter_source", replace="06:10", text="06:40"),
           en="The ferry time in the manuscript is wrong. Change just “06:10” to “06:40” in the source.",
           zh="原稿里的渡轮时间写错了，只把原文中的“06:10”改成“06:40”。")
    record(dict(own, enhance="chapter"), 9, dict(op="edit_chapter_source", text="雾散了，船还没来。"),
           en="Replace the entire chapter source with “雾散了，船还没来。” Keep my recorded lines intact.",
           zh="这一章的原文整段换成“雾散了，船还没来。”，已经录好的台词保留。",
           split="eval")


def test_reconsider_speaker_split(record, desk, studio, split):
    record(split, 10, dict(op="resplit_chapter"),
           en="Revisit the speaker breaks in this saved chapter. Show me a fresh split and keep the matching takes.",
           zh="重新看看这一章该在哪儿换说话人。先给我看新的分句，能对上的录音要保留。")
    studio.workflow.shelf.save_lines(split["book"], 2, [dict(text="Incomplete draft", label="NARRATOR", voice="Host")])
    record(dict(split, chapter=2, enhance="chapter"), 10, dict(op="resplit_chapter"),
           en="My draft lines are out of date. Try splitting the second chapter again from its saved manuscript.",
           zh="之前拆出来的台词已经过时了，试着根据保存的原文重新拆分第二章。",
           split="eval")


def test_chapter_batch_selection(record, desk, fresh):
    record(fresh, 11, dict(op="plan_chapter_queue", chapters=[1, 4]),
           verify=_handoff("queue_book_chapters", chapters=[1, 4]),
           en="Mark only chapters one and four for the next production run. I'll start it myself.",
           zh="下一批只勾上第一章和第四章，等我自己启动制作。")
    record(dict(fresh, chapter=2, enhance="book"), 11, dict(op="plan_chapter_queue", remaining=True),
           verify=_handoff("queue_book_chapters", chapters=[1, 2, 4]),
           en="Line up all the unfinished chapters for me to check. Skip the excluded ones and wait before recording.",
           zh="把还没做完的章节都列出来让我核对，跳过已排除的章节，先别开始录制。",
           split="eval")


def test_linked_timeline(record, desk, book, own):
    record(book, 12, dict(op="open_chapter_timeline"),
           en="Take me to the timeline linked to this chapter so I can see where its narration sits.",
           zh="打开本章关联的时间线，我想看看旁白在什么位置。")
    record(dict(own, enhance="chapter"), 12, dict(op="open_chapter_timeline"),
           en="Open this personal chapter in the timeline editor. I want to keep working on the original.",
           zh="在时间线编辑器里打开这个个人章节，我要直接在原来的章节上继续做。",
           split="eval")


def test_dialogue_copy(record, desk, book):
    record(book, 13, dict(op="copy_scene", first=1, last=2),
           en="Copy just the first two recorded lines into a separate scene I can edit.",
           zh="只复制录好的前两句，单独做成一个可以编辑的场景。")
    record(dict(book, chapter=2, startLine=2, endLine=4), 13, dict(op="copy_scene", spatial=True),
           en="Make an independent scene from the highlighted passage, with the speakers spread across the stereo field.",
           zh="把选中的这段做成独立场景，让几个说话人的声音在左右声道里错开。",
           split="eval")


def test_scene_score(record, desk, scene):
    record(scene, 14, dict(op="score_scene", mood="memory", effect="paper", effect_line=5),
           en="Give this scene a nostalgic score. Put a paper rustle on the fifth line.",
           zh="给这场戏配一段有怀旧感的音乐，第五句加上翻纸声。")
    project = desk.store.load(scene["project"])
    _, bed = desk.store.add_track(project.id, "Rehearsal bed", "music")
    desk.store.add_clip(project.id, bed.id, takes=[next(iter(project.clips.values())).take])
    record(scene, 14, dict(op="score_scene", mood="revelation", music_break_line=4, mute_existing=True),
           en="Mute the old backing for a new score built around a revelation. Let line four land without music.",
           zh="先把旧背景轨静音，围绕真相揭晓重新配乐。第四句留白，让它在没有音乐的时候说出来。",
           split="eval")


def test_choose_backing(record, desk, book):
    record(dict(book, line=2), 15, dict(op="import_backing_audio", layer="music"),
           verify=_handoff("pick_backing_audio", layerKind="music", line=2),
           en="I'll pick a music file from my computer. Start it at the selected line.",
           zh="我要从电脑里选一段配乐，从选中的这句开始放。")
    record(dict(book, chapter=2), 15, dict(op="import_backing_audio", layer="effects", line=4),
           verify=_handoff("pick_backing_audio", layerKind="effects", line=4),
           en="I already have a door creak recorded. Let me choose the file and place it at the start of line four.",
           zh="我已经录好了门轴的吱呀声，让我选文件，把这个音效放在第四句开头。",
           split="eval")


def test_fit_personal_runtime(record, desk, studio, own):
    record(own, 16, dict(op="fit_chapter_duration"),
           en="This personal chapter runs long. Estimate the reading speeds that would fit my saved time limit.",
           zh="这章读下来超时了，按已经设好的目标时长，帮我估算该用多快的语速。")
    studio.workflow.shelf.own_target(own["chapter"], 11)
    record(dict(own, enhance="chapter"), 16, dict(op="fit_chapter_duration"),
           en="My next reading needs to fill the longer target I set. Preview a slower pace with the same pauses.",
           zh="下次录音想读满我刚调长的目标时长。停顿别动，先看看语速该放慢多少。",
           split="eval")
