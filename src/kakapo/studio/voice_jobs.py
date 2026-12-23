"""Voice workers, progress reports and process lifetime."""
import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid

from kakapo import config, memory
from kakapo import models as catalog
from kakapo.storage import write_json


def design_plugin():
    """The plugin whose worker designs voices (services/steps.py, the "design" step) here, whatever its state, or None."""
    from kakapo.services import steps

    try:
        return steps.candidate("design")
    except Exception:  # the plugins cannot be read: the catalogue says the rest
        return None


def design_languages():
    """The description languages the voice design plugin declares (design_voice/1 languages); empty when none is known."""
    p = design_plugin()
    try:
        return tuple(p.manifest.op("design_voice/1").languages) if p is not None else ()
    except Exception:  # an unreadable manifest: nothing is declared
        return ()


def breeze_ready():
    """Voices can be designed here: the design step's plugin (Breeze TTS 2) has its environment and weights, as its
    row in the Models sheet says (models.py reads them from its manifest). Its worker runs in that environment (the
    mlx-audio runtime's, made from its lock) from those weights."""
    p = design_plugin()
    m = catalog.BY_ID.get(p.manifest.catalogue.get("id") if p is not None else config.BREEZE)
    return bool(m) and catalog.env_state(m)[1] and catalog.weights_ready(m)


def why_failed(st, code):
    """One readable line for a command that failed: its own `error: ...` line, else the exception it died of, else
    its last lines (colour codes removed)."""
    log = [re.sub(r"\x1b\[[0-9;]*m", "", x) for x in st["log"]]
    err = [x for x in log if x.startswith("error: ")]
    if err:
        return err[-1][7:]
    died = [x.strip() for x in log if re.match(r"\s*[\w.]*(Error|Exception)\b", x)]
    return died[-1] if died else "\n".join(log[-3:]) or f"exit code {code}"


class VoiceJobs:
    """Manage child processes for one Studio. Manual and book designs share the same GPU reservation."""

    def __init__(self, engine, designer=None):
        self.engine = engine
        self.designer = designer or [config.pipeline_python(), "-m", "kakapo.casting.design"]
        self.processes = {}
        self.bank = {}
        self.design_lock = threading.Lock()
        memory.register("designer", self.design_lock.locked, self.design_gb, lambda: None, lock=self.design_lock)

    @staticmethod
    def design_gb():
        # The designer, listener and scorers are resident together for the duration of a design.
        return memory.need_of(config.BREEZE, 11.0) + memory.need_of("asr", 7.0) + memory.need_of("emotion", 5.0)

    def close(self):
        self.stop_bank_build()
        for key, process in list(self.processes.items()):
            if key != "bank":
                process.terminate()

    def bank_busy(self):
        if self.bank.get("state") == "running":
            return f"the voice bank {self.bank.get('name')} is being built and uses the GPU; wait for it or cancel it"

    def follow(self, cmd, st, env, key=None, own_group=False):
        """Run a command to its end, keeping st (stage, frac, msg, log, result) current from its `@@ {json}` lines.
        Returns its exit code. key: registers the process in `self.processes` so it can be stopped."""
        with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env, cwd=self.engine.root, errors="replace", start_new_session=own_group) as p:
            if key:
                self.processes[key] = p
            try:
                for line in p.stdout:
                    line = line.rstrip()
                    if line.startswith("@@ "):
                        msg = json.loads(line[3:])
                        if msg.get("done"):
                            st["result"] = msg
                            st.pop("now", None)
                        else:
                            st.update(stage=msg.get("stage", st["stage"]), frac=msg.get("frac", st["frac"]), msg=msg.get("msg", ""))
                            # a designer's takes (casting/design.py): the one being made, how each came out, what is planned
                            who = {"voice": msg["voice"]} if msg.get("voice") else {}
                            if msg.get("now"):
                                st["now"] = {**who, **msg["now"]}
                            if msg.get("take"):
                                st["takes"] = (st.get("takes", []) + [{**who, **msg["take"]}])[-300:]
                            if msg.get("plan"):
                                st.setdefault("plan", {}).setdefault(msg.get("voice") or "", {}).update(msg["plan"])
                    elif line:
                        st["log"] = (st["log"] + [line])[-30:]
            finally:
                if key:
                    self.processes.pop(key, None)
        return p.returncode

    def stop_bank_build(self):
        p = self.processes.get("bank")
        if p is not None and p.poll() is None:
            self.bank["cancelled"] = True
            try:
                os.killpg(p.pid, 15)
            except (ProcessLookupError, PermissionError):
                p.terminate()
            return True
        return False

    def run_design(self, specs, st, should_stop=None):
        """Design voices in the background command (`kakapo design --spec`), one design at a time, with room made
        for it (memory.py: Drama 3 and Breeze TTS 2 take turns). st is kept current (stage, frac, msg, log). Returns the
        command's result ({voices: [...]})."""
        folder = os.path.join(self.engine.custom, "uploads", "design_" + uuid.uuid4().hex[:8])
        os.makedirs(folder, exist_ok=True)
        spec_path = os.path.join(folder, "specs.json")
        write_json(spec_path, specs, sync=False)
        key = "design_" + os.path.basename(folder)
        try:
            with self.design_lock:
                memory.make_room("designer", self.design_gb(), wait=True)
                env = dict(config.child_env(), KAKAPO_BANK=self.engine.bank_name)
                if should_stop is not None:
                    def watch():
                        while key not in self.processes and self.design_lock.locked():
                            time.sleep(0.2)
                        while key in self.processes:
                            if should_stop():
                                p = self.processes.get(key)
                                if p:
                                    p.terminate()
                                return
                            time.sleep(0.5)
                    threading.Thread(target=watch, daemon=True).start()
                code = self.follow([*self.designer, "--spec", spec_path], st, env, key=key)
            self.engine.load_bank()
            res = st.pop("result", None)
            if code != 0 and not res:
                raise RuntimeError(why_failed(st, code))
            return res or {"voices": []}
        finally:
            shutil.rmtree(folder, ignore_errors=True)
