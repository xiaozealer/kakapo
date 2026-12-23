"""Protocol compatibility, honest measurement, and private local timing estimates."""
import threading

from kakapo.runtime.progress import current, snapshot
from kakapo.runtime.timings import Timings
from sdk.kakapo_plugin._vs_worker import Cancelled, Worker, report_units


def test_measurements_take_precedence_and_stale_estimates_expire():
    live = dict(stage="running", started=10, frac=.87)
    assert current(live, 12)["source"] == "unknown"
    live["expected_s"] = 8
    assert current(live, 12)["fraction"] == .25
    assert current(live, 12)["source"] == "estimated"
    assert "fraction" not in current(live, 18)
    live["work"] = dict(completed=2, total=3, unit="chunks")
    assert current(live, 15)["fraction"] == 2 / 3
    for bad in (0, None, 1, True, float("inf"), "5"):
        assert "fraction" not in snapshot("download", completed=2, total=bad, unit="bytes")


def test_measured_events_and_cancellation_are_backward_compatible():
    w = Worker.__new__(Worker)
    w._cancel = threading.Event()
    messages = []
    w._say = messages.append
    progress = w._progress_for(7)
    progress(None, "working")
    progress(None, "working")
    report_units(progress, 2, 5, "steps", "diffusing", legacy=.9)
    assert len(messages) == 2
    assert messages[-1]["params"] == dict(id=7, frac=.9, stage="diffusing", work=dict(completed=2, total=5, unit="steps"))
    legacy = []
    report_units(lambda *x: legacy.append(x), 1, 3, "items", "running")
    assert legacy == [(1 / 3, "running")]
    w._cancel.set()
    try:
        progress()
    except Cancelled:
        return
    raise AssertionError("heartbeat failed to observe cancellation")


def test_only_consistent_similar_requests_contribute_to_estimates(tmp_path):
    history = Timings(tmp_path)
    args = ("a-private-id", "speak/1", [{"text": "a private line"}], {"seed": 1})
    key = history.key(*args, True)
    assert history.key(*args, False) != key
    for sample in (False, float("nan"), -1, 9, 10):
        history.record(key, sample)
    assert history.expected(key) is None
    history.record(key, 11)
    assert Timings(tmp_path).expected(key) == 10
    assert "private" not in history.path.read_text()
    history.record(key, 55)
    history.record(key, 60)
    assert history.expected(key) is None
