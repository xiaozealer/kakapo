"""The bundled dots.tts.edit plugin with its model replaced by a stand-in, for tests: no model is loaded or run.

    reg = registry(folder, variant="mlx")   # the plugin's own plugin.toml, and a worker.py that runs this file
    pool = make_pool(ws, folder)            # workers started with this python

Run as the worker (python edit_standin.py), it loads the plugin's own worker.py by path, subclasses its worker and
replaces only the model calls (load_model, edit_pass, release): the lowering into instructions and passes, the checks,
the files and the protocol are the plugin's own. The stand-in copies the pass's source to its output (16-bit) and says
the words the instruction asks for (tags removed, <sub> and <ins> words kept, <del> words dropped). An instruction
containing "slow" takes about 3 s in small steps (so it can be stopped); one containing "fail" raises.

Environment:
  VS_EDIT_VARIANT   the variant the worker says it serves (default mlx)
  VS_STANDIN_LOG    a file each load and pass is appended to, as a JSON line ({"load": ...} or {"req": ...})
  VS_STANDIN_LOAD_FAIL  set: the model does not load (as when its weights are missing)
"""
import html
import importlib.util
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
FOLDER = ROOT / "src" / "kakapo" / "plugins" / "dots.tts-edit"
PLATFORM = {"mlx": "darwin-arm64", "cuda": "linux-x86_64"}


def record(obj):
    log = os.environ.get("VS_STANDIN_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as f:
            f.write(json.dumps(obj, ensure_ascii=False) + "\n")


def said(ins):
    ins = re.sub(r'<sub targ="([^"]*)">.*?</sub>', r"\1", ins)
    ins = re.sub(r"<del>.*?</del>", "", ins)
    return html.unescape(re.sub(r"<[^>]+>", "", ins)).strip()


def serve():
    sys.path.insert(0, str(FOLDER))  # the plugin's own lowering.py and _vs_worker.py, as when it is started by path
    spec = importlib.util.spec_from_file_location("dots_edit_worker", FOLDER / "worker.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    class StandIn(mod.DotsEdit):
        variant = os.environ.get("VS_EDIT_VARIANT") or "mlx"

        def load_model(self, weights):
            record({"load": weights, "variant": self.variant})
            if os.environ.get("VS_STANDIN_LOAD_FAIL"):
                raise FileNotFoundError("the MLX editing weights are missing: /nowhere")
            return {"model": "stand-in", "variant": self.variant}

        def edit_pass(self, req, progress):
            import soundfile as sf

            record({"req": req})
            if "fail" in req["instruction"]:
                raise RuntimeError("the fake model failed")
            if "slow" in req["instruction"]:
                for k in range(30):
                    time.sleep(0.1)
                    progress(k / 30)
            y, sr = sf.read(req["source"], dtype="float32")
            sf.write(req["out"] + ".part.wav", y, sr, subtype="PCM_16")
            shutil.move(req["out"] + ".part.wav", req["out"])
            auto_off = req.get("use_xvector") == "auto" and not re.search(r"<(sub|ins|del|pitch|rate|pause)\b", req["instruction"])
            return {"dur": round(len(y) / sr, 2), "target_text": said(req["instruction"]),
                    "use_xvector": False if req.get("use_xvector") is False or auto_off else True}

        def release(self):
            pass

    StandIn().serve()


def registry(folder, variant="mlx"):
    """A registry with the stand-in dots.tts-edit in `folder` (its own plugin.toml), for `variant`'s backend and platform."""
    from kakapo.runtime import registry as rg

    d = Path(folder) / "dots.tts-edit"
    d.mkdir(parents=True, exist_ok=True)
    shutil.copy(FOLDER / "plugin.toml", d / "plugin.toml")
    (d / "worker.py").write_text(f"import runpy\nrunpy.run_path({str(HERE / 'edit_standin.py')!r}, run_name='__main__')\n")
    return rg.load(backend=variant, platform=PLATFORM[variant], bundled=Path(folder), installed=False)


def make_pool(ws, folder, variant="mlx", log=None, **kw):
    """A pool that starts the stand-in with this python (GPU lane: kw gpu_lock), its log in `folder`."""
    from kakapo.runtime.pool import Pool

    def environment():
        e = dict(os.environ, VS_EDIT_VARIANT=variant)
        if log:
            e["VS_STANDIN_LOG"] = str(log)
        return e

    kw.setdefault("make_room", False)
    return Pool(lambda plugin: sys.executable, workspace=ws, env=environment, log_path=os.path.join(str(folder), "plugins.log"), **kw)


if __name__ == "__main__":
    serve()
