"""Review and workspace examples on synthetic narration and test tones."""
from kakapo import book_memory
from kakapo.studio import memory_api
from tests.test_assistant_books import studio as studio
from tests.test_conversation import desk as desk


def test_chapter_review(record, studio):
    session = dict(studio.context, workspace="review", line=None, reviewSession=1)
    script = dict(studio.context, workspace="script", line=None)
    record(script, 27, "ui.toggle_script_issues",
           en="Bring up the problems next to my script.",
           zh="把文稿旁边的问题列表调出来。")
    record(script, 27, "ui.toggle_script_issues", split="eval",
           en="Toggle the chapter flags drawer while I read.",
           zh="我在读本章，帮我切换一下审听问题抽屉的显示状态。")
    record(session, 29, dict(op="preview_repairs", lines=[1, 2]),
           en="For each of the first two lines, let me compare the suggested repair with the original.",
           zh="前两句的修复建议都想听一听，每句分别和原录音对比。")
    record(session, 29, dict(op="preview_repairs", lines=[2]), split="eval",
           en="Before I decide, play the proposed correction on line 2 alone.",
           zh="我还没决定，先单独听一下第 2 句的修正版。")
    record(session, 32, dict(op="set_review_pace", unit="words", minimum=164),
           en="For this review, flag narration below 164 words per minute.",
           zh="这次审听把每分钟少于 164 个单词的旁白标出来。")
    record(session, 32, dict(op="set_review_pace", unit="words", minimum=137), split="eval",
           en="Set the slow-reading warning in this report to 137 words per minute. Leave the audio alone.",
           zh="把这份报告的慢读提醒下限设成每分钟 137 个单词，录音保持原样。")
    record(session, 33, dict(op="forget_review"),
           en="Clear this chapter's temporary review report.",
           zh="清掉当前章节这一次的审听报告。")
    record(session, 33, dict(op="forget_review"), split="eval",
           en="I need a clean slate for the next listen. Dismiss just the open report.",
           zh="下次想从头再听，先移除打开的这份临时报告。")


def test_performance(record, studio):
    selected = studio.context
    third = dict(selected, line=3)
    record(selected, 28, "ui.compare_performances",
           en="Open the take comparison panel for the selected line.",
           zh="打开所选这句的录音版本对比面板。")
    record(third, 28, "ui.compare_performances", split="eval",
           en="Show the comparison window so I can see whether this narration has another take.",
           zh="调出对比窗口，我想看看这句旁白有没有其他录音版本。")
    record(selected, 30, "ui.estimate_performance",
           en="Assess the emotional delivery in the selected question.",
           zh="分析一下选中这句问话听起来是什么情绪。")
    record(dict(selected, line=4), 30, dict(op="repair"),
           en="Prepare a retake of Teo’s selected line. I want to audition it before replacing anything.",
           zh="只给 Teo 的这句对白重录一版，先试听，再决定是否替换。")
    record(dict(selected, line=1), 30, "ui.estimate_performance", split="eval",
           en="Check how the narrator delivered this opening line, including the emotion in the voice.",
           zh="帮我审听这句开场旁白的表演，特别留意声音里的情绪。")
    record(third, 30, dict(op="repair"), split="eval",
           en="Prepare a replacement take for the highlighted narration so I can hear it first.",
           zh="给高亮的旁白准备一版重录，先让我试听。")


def test_direction_history(record, studio, desk):
    workflow = studio.workflow
    shelf = workflow.shelf
    bid = studio.context["book"]
    history = memory_api.History(workflow, shelf.get)
    desk.service.note_history = history
    book, lines = history.chapter(bid, 1)
    for note in ["Wait for an answer", "Almost convinced"]:
        edit = book_memory.remember(book, 1, "Nia", "arc", note, voice="Host")
    shelf.save(book)
    history.record(bid, memory_api.Undo(memory_api._revision(book, 1, lines), "Nia", "arc", "", "local", edit, 1))
    ctx = dict(studio.context, line=None)
    record(ctx, 31, dict(op="restore_direction_note"),
           en="Bring back the previous direction note I edited for this chapter.",
           zh="把我上次改的本章表演笔记恢复成修改前的内容。")
    record(ctx, 31, dict(op="restore_direction_note"), split="eval",
           en="I changed my mind about my last character note. Show me the undo for it.",
           zh="刚才改的那条角色提示我又犹豫了，看看怎么撤回这次编辑。")


def test_paired_checks(record, desk):
    ctx = dict(workspace="timeline", project=desk.p.id, clip="c1")
    record(ctx, 34, dict(op="compare_output", workflow="separation", source_name="Theme", source_take=1),
           en="Compare this separated clip against take 1 of Theme as the original.",
           zh="用 Theme 的第一个版本作原始音频，核对所选片段的分离效果。")
    project = desk.store.load(desk.p.id)
    project.clip("c3").name = "Guide read"
    project.track(project.clip("c3").track).kind = "dialogue"
    project.track(project.clip("c3").track).extra.pop("layer", None)
    desk.store.save(project)
    record(ctx, 34, dict(op="compare_output", workflow="voice_clone", reference_name="Guide read"), split="eval",
           en="For a voice clone check, use the clip named Guide read as the reference for my selection.",
           zh="请检查选中的克隆声音，参考音频用名为 Guide read 的片段。")


def test_navigation(record, desk, studio):
    ctx = dict(workspace="timeline", project=desk.p.id)
    selected = dict(ctx, clip="c1")
    record(ctx, 59, "ui.show_keyboard_shortcuts",
           en="Pull up the shortcut cheat sheet.",
           zh="调出键盘快捷键速查表。")
    record(studio.context, 59, "ui.show_keyboard_shortcuts", split="eval",
           en="Where can I find the key bindings? Open that panel for me.",
           zh="我想看看按键对应哪些功能，帮我打开快捷键面板。")
    record(ctx, 60, "ui.review_output",
           en="Switch over to the output-checking panel.",
           zh="切换到检查成品的面板。")
    record(selected, 60, "ui.review_output", split="eval",
           en="Show me the page for checking the finished audio before delivery.",
           zh="交付前我想检查成品，请显示检查输出的页面。")
    record(selected, 61, "ui.review_issues",
           en="Take me to the recording fixes tab.",
           zh="请切换到录音修复的标签页。")
    record(ctx, 61, "ui.review_issues", split="eval",
           en="Let me look at the list of recording issues in Review.",
           zh="让我看看审听页面里列出的录音问题。")
    record(ctx, 62, "ui.show_review",
           en="Move from the timeline to Review.",
           zh="从时间线切到审听工作区。")
    record(dict(selected, workspace="review"), 62, "ui.show_timeline",
           en="Switch out of Review and show me the project timeline.",
           zh="从审听工作区切回项目时间线。")
    record(selected, 62, "ui.show_review", split="eval",
           en="I've picked the clip to check. Take me to the Review workspace.",
           zh="要检查的片段选好了，带我去审听工作区。")
    record(dict(selected, workspace="review"), 62, "ui.show_timeline", split="eval",
           en="I’m done inspecting. Back to the timeline, please.",
           zh="检查完了，回到时间线。")
