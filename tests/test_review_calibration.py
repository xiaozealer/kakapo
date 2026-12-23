"""Neither installed models nor recordings are required to exercise the calibration boundary."""

import json

import pytest

from kakapo.reviewer import calibration


def bundle():
    sizes = {"click": 7, "hidden_clipping": 8, "click_fallback": 11, "whisper": 4, "identity": 4}
    return {"schema": calibration.SCHEMA, "models": {k: [0, [0] * v, 1] for k, v in sizes.items()}}


def test_complete_bounded_local_calibration(tmp_path):
    path = tmp_path / "local.json"
    data = bundle()
    path.write_text(json.dumps(data))
    assert calibration._load(str(path))["identity"] == (0, (0, 0, 0, 0), 1)
    assert calibration._load(None) == {}
    with pytest.raises(KeyError):
        calibration.model("unknown")
    with pytest.warns(RuntimeWarning, match="Using signal checks"):
        assert calibration._load("local.json") == {}


@pytest.mark.parametrize("fault", ["version", "extra", "short", "missing", "nested", "nan", "big", "binary", "bool"])
def test_reject_partial_or_damaged_fit(tmp_path, fault):
    path = tmp_path / "local.json"
    content = bundle()
    heads = content["models"]
    if fault == "version":
        content["schema"] = "unknown/2"
    if fault == "extra":
        heads["arbitrary"] = heads["click"]
    if fault == "short":
        heads["click"][1].pop()
    if fault == "missing":
        del heads["whisper"]
    if fault == "nested":
        heads["identity"][1][3] = {}
    if fault == "nan":
        heads["click_fallback"][0] = float("nan")
    if fault == "bool":
        heads["hidden_clipping"][2] = True
    raw = json.dumps(content).encode()
    if fault == "big":
        raw += b" " * 16384
    if fault == "binary":
        raw = b"\xff\x00"
    path.write_bytes(raw)
    with pytest.warns(RuntimeWarning, match="Using signal checks"):
        assert calibration._load(str(path)) == {}
