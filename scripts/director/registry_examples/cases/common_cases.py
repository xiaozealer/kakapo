"""Cross-release contract checks. The exact same cases run on the registry baseline and the migration."""

import numpy as np
import soundfile as sf

from kakapo.project.store import LOCKED
from tests.test_assistant_books import studio as studio
from tests.test_conversation import act, stamp
from tests.test_conversation import desk as desk


def test_compound_edits(record, desk):
    ctx = dict(workspace="timeline", project=desk.p.id, clip="c1")
    old = stamp(desk)

    def verify(pan, gain):
        def transaction(card):
            assert card["action"] == "timeline_transaction" and len(card["audio"]) == 2
            assert stamp(desk) == old
            receipt = act(desk, card)
            changed = desk.store.load(desk.p.id)
            assert changed.clip("c1").pan == pan and changed.clip("c1").gain_db == gain
            assert changed.clip("c1").take == desk.p.clip("c1").take
            assert changed.clip("c2") == desk.p.clip("c2") and changed.clip("c3") == desk.p.clip("c3")
            act(desk, receipt, undo=True)
            assert stamp(desk) == old
        return transaction

    record(ctx, "pan-and-level", [dict(op="timeline_clip", pan=.38), dict(op="timeline_clip", gain_db=-5)],
           en="Place the selected recording 38% to the right and set its gain to -5 dB.",
           zh="把选中的录音声像向右偏 38%，增益设为 -5 dB。", verify=verify(.38, -5))
    record(ctx, "pan-and-level", [dict(op="timeline_clip", gain_db=-7), dict(op="timeline_clip", pan=-.16)],
           en="Set this clip at -7 dB, with the pan 16% left.",
           zh="这个片段的电平设为 -7 dB，声像左移 16%。", split="eval", verify=verify(-.16, -7))


def test_waveform(record, desk):
    old = stamp(desk)
    ctx = dict(workspace="timeline", project=desk.p.id, clip="c1", rangeStart=.31, rangeEnd=1.43, direct=True)

    original = desk.p.clip("c1")
    samples, rate = sf.read(desk.store.recording_path(original.take), always_2d=True)

    def only_within(start, end, scale):
        def transaction(card):
            assert card.get("audio") and stamp(desk) == old
            receipt = act(desk, card)
            current = desk.store.load(desk.p.id)
            result = current.clip("c1")
            assert result.trim == original.trim and result.placement == original.placement
            assert result.take != original.take and original.take in result.takes
            assert current.tracks == desk.p.tracks
            assert all(current.clip(k) == desk.p.clip(k) for k in ("c2", "c3"))
            audio, sr = sf.read(desk.store.recording_path(result.take), always_2d=True)
            assert sr == rate and audio.shape == samples.shape
            left, right = (round((original.trim["start_s"] + x) * rate) for x in (start, end))
            np.testing.assert_array_equal(audio[:left], samples[:left])
            np.testing.assert_array_equal(audio[right:], samples[right:])
            # The editor crossfades the boundaries. Check the requested change inside the range.
            center = slice(left + 250, right - 250)
            np.testing.assert_allclose(audio[center], samples[center] * scale, atol=1e-7)
            act(desk, receipt, undo=True)
            assert stamp(desk) == old
        return transaction

    record(ctx, "waveform", dict(op="range", effect="level", gain_db=-8),
           en="Reduce just this highlighted section by 8 dB.",
           zh="仅将这段高亮的选区降低 8 dB。", verify=only_within(.31, 1.43, 10 ** (-8 / 20)))
    record(dict(ctx, rangeStart=2.3, rangeEnd=3.17), "waveform", dict(op="range", effect="mute"),
           en="Silence only the marked range in the waveform.", zh="只静音波形上框出的部分。",
           split="eval", verify=only_within(2.3, 3.17, 0))


def test_book(record, studio):
    chapter = dict(studio.context, enhance="auto", line=None)
    record(chapter, "book-review", dict(op="review"),
           en="Review this chapter's saved takes and point out issues.",
           zh="审听本章已有录音，指出存在的问题。")
    record(dict(chapter, line=4, chapter=2), "book-review", dict(op="review"),
           en="Check only this line for recording problems.", zh="帮我检查这句录音有没有问题。", split="eval")
    record(dict(chapter, line=2), "book-direction", dict(op="inspect_performance"),
           en="What direction is saved on this line?", zh="选中这句目前保存的表演指示是什么？")
    record(dict(chapter, line=3, chapter=2), "book-direction", dict(op="inspect_performance"), split="eval",
           en="Show me how the highlighted narration is directed.", zh="显示高亮旁白现有的演绎要求。")


def test_consultation(record, desk):
    current = dict(workspace="timeline", project=desk.p.id)

    def untouched(card):
        assert not card.get("token") and not card.get("command")

    record(current, "needs-selection", dict(kind="clarify", text=dict(en="Which clip should I trim?", zh="应该剪短哪一个片段？")),
           en="Trim it a bit.", zh="帮我剪短一点。", verify=untouched)
    record(current, "needs-selection", dict(kind="clarify", text=dict(en="Which track should move?", zh="需要移动哪一条音轨？")),
           en="Move that one to the top.", zh="把那个移到最上面。", split="eval", verify=untouched)
    desk.p.track("t1").extra[LOCKED] = True
    desk.store.save(desk.p)
    protected = dict(current, clip="c1")
    record(protected, "respect-lock", dict(kind="unavailable", text=dict(en="This track is locked. No change was made.", zh="这条音轨处于锁定状态，没有改动。")),
           en="Change the pan of this locked track without unlocking it.",
           zh="保持锁定，调整这条已锁音轨的声像。", verify=untouched)
    record(protected, "respect-lock", dict(kind="unavailable", text=dict(en="The selected take is protected.", zh="当前选择的录音受保护。")),
           en="Replace the take even though this track is locked.", zh="就算这条轨道锁着，也给我替换所选录音。",
           split="eval", verify=untouched)
