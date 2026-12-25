"""df.enhance's two functions the worker calls. init_df records what it was asked (VS_FAKE_DF_LOG, one JSON line);
enhance turns the audio down to a quarter, or to the attenuation limit's floor when one is given."""
import json
import os

from df import utils
from df.io import load_audio, resample, save_audio  # noqa: F401  (the real module imports these: the worker must stub df.io)


def init_df(model_base_dir=None, post_filter=False, log_level="INFO", log_file="enhance.log", **kw):
    utils.get_git_root()
    if not any(os.scandir(os.path.join(model_base_dir, "checkpoints"))):
        exit(1)
    if os.environ.get("VS_FAKE_DF_EXIT"):
        exit(1)  # as init_df does when no checkpoint loads
    log = os.environ.get("VS_FAKE_DF_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as f:
            f.write(json.dumps({"folder": model_base_dir, "post_filter": post_filter, "log_level": log_level, "log_file": log_file}) + "\n")
    return object(), object(), "DeepFilterNet3"


def enhance(model, df_state, audio, pad=True, atten_lim_db=None):
    assert pad is True and audio.ndim == 2, (pad, audio.shape)
    gain = 0.25 if not atten_lim_db else max(0.25, 10 ** (-abs(atten_lim_db) / 20))
    return audio * gain
