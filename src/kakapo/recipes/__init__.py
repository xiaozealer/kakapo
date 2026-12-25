"""Intents: what the user asks for, in their words, and the plan it becomes (CONTRACTS.md section 9.3).

    intents = load()                                              # every intent of every file here
    for_project(project, "c1", registry, executor)                # those that apply to clip c1, each with available
    plan("dub", project, "c1", {"to": "zh"}, executor)            # {plan, preview, runnable, problem}; nothing runs

An intent is data: one TOML file per group in this folder (a new product is a new file). A file says `group = "…"` and
has one [[intent]] table per intent, with id, title {en, zh}, about {en, zh}, needs (clip | none), kinds (the clip
kinds it applies to), params ([[intent.param]]: name, label {en, zh}, type, default?, required?, choices?, prefill?:
"words" starts a text parameter with what the selected clip says, given to the page as the parameter's "value") and its plan
as a template ([[intent.step]]: op, clip?, plugin?, args?, what {en, zh}).

The template language, all of it:
- every value is plain TOML and is copied into the plan as it is, except:
- a string that is exactly "$clip" becomes the selected clip's id;
- a string that is exactly "$<name>" becomes the value of the parameter <name> (its default when not given), keeping
  its type (a number stays a number);
- a table {step = n} or {step = n, pick = "speech" | 2} is a reference to what step n (from 0) of the same plan made,
  passed to the executor as it is (runtime/executor.py resolves it when the step starts);
- a value that comes out empty (an absent parameter, "", an empty list or table) is left out of the step, so an
  optional parameter simply disappears;
- in a step's `what` (the preview's words, not part of the plan) "{<name>}" is replaced by the parameter's value.
Nothing else: no conditions, no loops, no string building. Every "$<name>" must name a parameter and every reference an
earlier step, which load() checks.

Nothing here knows any particular model: which model would run each step, and why, is the executor's own choice
(Executor.choice), made without running.

A plugin brings intents of its own the same way: files of this format in its folder's `recipes/` (of_plugin). Such an
intent is called "<plugin id>:<id>", is offered beside the studio's own (everything), and its steps for the operations
the plugin does are run by that plugin; it can be used once the plugin is set up, and is listed with the sentence of
what is still needed until then."""
from __future__ import annotations

import re
import tomllib
from pathlib import Path

from kakapo.runtime import registry as rg

FOLDER = Path(__file__).resolve().parent
GROUPS = ("improve", "add", "translate")
NEEDS = ("clip", "none")
PARAM_TYPES = ("text", "longtext", "lang", "number", "voice", "choice")
PREFILLS = ("words",)  # what a text parameter may start with: "words", what the selected clip says (its "value" in for_project)
CLIP_KINDS = ("audio", "speech", "music", "effect")
LANG_RE = re.compile(r"^[a-z]{2,3}(-[A-Za-z0-9]{1,8})*$")
PLUGIN_FOLDER = "recipes"       # a plugin's own intents: <plugin folder>/recipes/*.toml
PLUGIN_MAX = 12                 # intents one plugin may bring
TITLE_MAX, ABOUT_MAX = 60, 300  # characters of a plugin's title and about, in each language (they are shown in menus)

# what each operation does, for the sentence of an intent whose operation has no model: "No model that can … is set up yet."
OP_WORDS = {
    "separate": ("separate speech from music", "分离人声和音乐"),
    "enhance": ("clean up a recording", "清理录音"),
    "edit_speech": ("change the words of a recording", "修改录音里说的话"),
    "transcribe": ("transcribe speech", "转写语音"),
    "translate": ("translate", "翻译"),
    "speak": ("speak text", "朗读文字"),
    "convert_voice": ("change a voice", "换声音"),
    "music": ("make music", "生成音乐"),
    "sfx": ("make sound effects", "生成音效"),
    "emotion": ("hear the mood of speech", "听出语音的情绪"),
    "diarize": ("tell who speaks when", "分辨谁在什么时候说话"),
    "chat": ("answer in writing", "用文字回答"),
    "design_voice": ("design a voice", "设计声音"),
    "embed_speaker": ("tell voices apart", "分辨不同的声音"),
    "score_quality": ("score how clean speech sounds", "给语音的音质打分"),
}


class RecipeError(ValueError):
    """An intent that cannot be loaded or planned; the message is one plain sentence, status the HTTP status."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.message, self.status = message, status


# ---------------- loading
def _two(v, where):
    if not isinstance(v, dict) or not all(isinstance(v.get(k), str) and v[k].strip() for k in ("en", "zh")):
        raise RecipeError(f"{where} needs words in English and in Chinese (en and zh).")
    return {"en": v["en"], "zh": v["zh"]}


def _names(value, out):
    """Every "$name" a template value uses, into out."""
    if isinstance(value, str) and value.startswith("$"):
        out.add(value[1:])
    elif isinstance(value, dict):
        for v in value.values():
            _names(v, out)
    elif isinstance(value, list):
        for v in value:
            _names(v, out)
    return out


def _refs(value, out):
    if isinstance(value, dict):
        if "step" in value:
            out.append(value)
        else:
            for v in value.values():
                _refs(v, out)
    elif isinstance(value, list):
        for v in value:
            _refs(v, out)
    return out


def _param(p, where):
    if not isinstance(p, dict) or not isinstance(p.get("name"), str) or not re.match(r"^[a-z][a-z0-9_]*$", p["name"]):
        raise RecipeError(f"{where}: each parameter needs a name of lowercase letters, digits and _.")
    where = f"{where}, parameter {p['name']}"
    if p.get("type") not in PARAM_TYPES:
        raise RecipeError(f"{where}: the type must be one of {', '.join(PARAM_TYPES)}.")
    out = {"name": p["name"], "label": _two(p.get("label"), where), "type": p["type"]}
    if p["type"] == "choice":
        ch = p.get("choices")
        if not isinstance(ch, list) or not ch:
            raise RecipeError(f"{where}: a choice needs its choices.")
        out["choices"] = list(ch)
    if "default" in p:
        out["default"] = p["default"]
    if "prefill" in p:
        if p["prefill"] not in PREFILLS or p["type"] not in ("text", "longtext"):
            raise RecipeError(f"{where}: prefill is one of {', '.join(PREFILLS)}, on a text parameter.")
        out["prefill"] = p["prefill"]
    out["required"] = bool(p.get("required", False))
    return out


def _intent(d, group, file):
    if not isinstance(d, dict) or not isinstance(d.get("id"), str) or not re.match(r"^[a-z][a-z0-9-]*$", d["id"]):
        raise RecipeError(f"{file}: each intent needs an id of lowercase letters, digits and -.")
    where = f"{file}, intent {d['id']}"
    needs = d.get("needs", "clip")
    if needs not in NEEDS:
        raise RecipeError(f"{where}: needs is clip or none.")
    kinds = d.get("kinds", [])
    if not isinstance(kinds, list) or any(k not in CLIP_KINDS for k in kinds) or (needs == "clip" and not kinds):
        raise RecipeError(f"{where}: kinds lists the clip kinds it applies to ({', '.join(CLIP_KINDS)}).")
    params = [_param(p, where) for p in d.get("param", [])]
    names = [p["name"] for p in params]
    if len(set(names)) != len(names) or "clip" in names:
        raise RecipeError(f"{where}: parameter names must differ from each other and from clip.")
    steps = d.get("step")
    if not isinstance(steps, list) or not steps:
        raise RecipeError(f"{where}: an intent needs at least one step.")
    tpl = []
    for i, s in enumerate(steps):
        sw = f"{where}, step {i}"
        if not isinstance(s, dict) or not isinstance(s.get("op"), str) or not s["op"]:
            raise RecipeError(f"{sw}: each step needs an op.")
        extra = set(s) - {"op", "clip", "plugin", "args", "what"}
        if extra:
            raise RecipeError(f"{sw}: a step has op, clip, plugin, args and what, not {', '.join(sorted(extra))}.")
        if "args" in s and not isinstance(s["args"], dict):
            raise RecipeError(f"{sw}: args must be a table.")
        body = {k: s[k] for k in ("clip", "plugin", "args") if k in s}
        used = _names(body, set())
        unknown = used - set(names) - {"clip"}
        if unknown:
            raise RecipeError(f"{sw}: there is no parameter {sorted(unknown)[0]}.")
        if "clip" in used and needs != "clip":
            raise RecipeError(f"{sw}: $clip is only for intents that need a clip.")
        for r in _refs(body, []):
            if not isinstance(r.get("step"), int) or not 0 <= r["step"] < i or set(r) - {"step", "pick"}:
                raise RecipeError(f"{sw}: a reference names an earlier step, like {{step = 0}}.")
        tpl.append({"op": s["op"], **body, "what": _two(s.get("what"), sw)})
    return {"id": d["id"], "group": group, "title": _two(d.get("title"), where), "about": _two(d.get("about"), where),
            "needs": needs, "kinds": list(kinds), "params": params, "steps": tpl, "file": file}


def load(folder=None) -> list:
    """Every intent of every *.toml file in `folder` (default: this package's), in file and then file order:
    [{id, group, title, about, needs, kinds, params, steps (the template), file}]. RecipeError for a file that is not
    right, naming it."""
    folder = Path(folder) if folder else FOLDER
    out, seen = [], set()
    for f in sorted(folder.glob("*.toml")):
        try:
            with open(f, "rb") as fh:
                data = tomllib.load(fh)
        except (OSError, tomllib.TOMLDecodeError) as ex:
            raise RecipeError(f"{f.name} cannot be read: {ex}.") from None
        group = data.get("group")
        if group not in GROUPS:
            raise RecipeError(f"{f.name}: group must be one of {', '.join(GROUPS)}.")
        for d in data.get("intent", []):
            it = _intent(d, group, f.name)
            if it["id"] in seen:
                raise RecipeError(f"{f.name}: there is already an intent called {it['id']}.")
            seen.add(it["id"])
            out.append(it)
    return out


def ops_of(intent) -> list:
    return list(dict.fromkeys(s["op"] for s in intent["steps"]))


# ---------------- the intents a plugin brings
def _title_key(title) -> str:
    return title["en"].rstrip(".… ").casefold()


def of_plugin(plugin, own=None) -> list:
    """The intents in a plugin's recipes/ folder (none when it has no such folder), as load() gives them, with:
    id "<plugin id>:<id>"; "plugin": {id, name}; and `plugin = <its id>` on each step whose operation the plugin does, so
    its own model runs them (other steps are chosen as for any intent). plugin: a registry Plugin (id, name, folder,
    manifest). own: the studio's own intents (default load()), whose titles a plugin's may not repeat.
    RecipeError, one sentence naming the file, for a folder that is not right: a file load() refuses, more than
    PLUGIN_MAX intents, words longer than TITLE_MAX / ABOUT_MAX, an operation that does not exist, a step that names
    another plugin, or an intent none of whose steps the plugin itself does."""
    folder = Path(plugin.folder) / PLUGIN_FOLDER
    if not folder.is_dir():
        return []
    intents = load(folder)
    if len(intents) > PLUGIN_MAX:
        raise RecipeError(f"{PLUGIN_FOLDER}/: a plugin may bring up to {PLUGIN_MAX} tasks, and this one has {len(intents)}.")
    from kakapo.ops.bindings import binding_for

    taken = {_title_key(x["title"]) for x in (load() if own is None else own)}
    out = []
    for it in intents:
        where = f"{PLUGIN_FOLDER}/{it['file']}, intent {it['id']}"
        for key, most in (("title", TITLE_MAX), ("about", ABOUT_MAX)):
            if any(len(v) > most for v in it[key].values()):
                raise RecipeError(f"{where}: its {key} may be up to {most} characters long.")
        if _title_key(it["title"]) in taken:
            raise RecipeError(f"{where}: the studio already has a task called {it['title']['en'].rstrip('.… ')}; give this one another name.")
        steps, does = [], False
        for i, s in enumerate(it["steps"]):
            if binding_for(s["op"]) is None:
                raise RecipeError(f"{where}, step {i}: there is no operation called {s['op']}.")
            if s.get("plugin") not in (None, plugin.id):
                raise RecipeError(f"{where}, step {i}: a plugin's task can name only the plugin itself ({plugin.id}).")
            if plugin.manifest.serves(s["op"]):
                does, s = True, {**s, "plugin": plugin.id}
            steps.append(s)
        if not does:
            raise RecipeError(f"{where}: at least one step must use an operation this plugin does ({', '.join(plugin.ops)}).")
        # A recipe targeting a single operation can offer exactly the languages its provider supports.
        op = plugin.manifest.op(steps[0]["op"]) if len(steps) == 1 else None
        if op and op.languages:
            for param in it["params"]:
                if param["type"] == "lang" and steps[0].get("args", {}).get("lang") == "$" + param["name"]:
                    param["choices"] = list(op.languages)
        out.append({**it, "id": f"{plugin.id}:{it['id']}", "steps": steps, "plugin": {"id": plugin.id, "name": plugin.name}})
    return out


def everything(registry=None, problems=None) -> list:
    """The studio's own intents, then those of every plugin that loaded (bundled first, each group by id). A plugin whose
    recipes are not right brings none, and the rest are unaffected: (plugin id, sentence) is added to `problems` when a
    list is given."""
    own = load()
    out = list(own)
    for p in (registry.plugins() if registry is not None else []):
        try:
            out += of_plugin(p, own)
        except RecipeError as ex:
            if problems is not None:
                problems.append((p.id, ex.message))
    return out


def _all(registry, executor) -> list:
    return everything(registry if registry is not None else getattr(executor, "registry", None))


def plugin_missing(plug, registry, executor=None) -> dict | None:
    """What a plugin's own intent still needs before it can be used, as a sentence in both languages; None when its
    plugin is here and set up (with an executor: as the executor counts set up)."""
    p = registry.get(plug["id"]) if registry is not None else None
    name = plug["name"]
    if p is None:
        return {"en": f"{name} is not added here any more.", "zh": f"{name} 已经不在这里了。"}
    if p.variant is None:
        return {"en": f"{name} has no build that runs on this computer.", "zh": f"{name} 没有能在这台电脑上运行的版本。"}
    if executor is None:
        return None
    from kakapo.runtime import setup

    if p.id in executor._installed():
        return None
    try:
        st = setup.state(p, executor.workspace)
        if not st["ready"]:
            return dict(st["next"])
    except Exception:
        pass
    return {"en": f"{name} is not set up yet: set it up in Models.", "zh": f"{name} 还没有安装：请在“模型”中安装。"}


# ---------------- what applies, and what is missing
def _op_name(op):
    return op.split("/")[0]


def missing_words(op) -> dict:
    en, zh = OP_WORDS.get(_op_name(op), (_op_name(op).replace("_", " "), _op_name(op)))
    return {"en": f"No model that can {en} is set up yet.", "zh": f"还没有设置能{zh}的模型。"}


def _serving(op, registry, executor):
    if executor is not None:
        return executor.candidates(op)
    return [p for p in registry.serving(op) if p.manifest.protocol == 1]


def _offered(p, op) -> bool:
    """Whether a person can choose the plugin for `op` in a task's model menu: one Kakapo may choose itself, or a model
    they added from their own folder (runtime/external.py), which is only ever used when chosen."""
    return p.manifest.op(op).auto or p.source == "external"


def view(intent, registry=None, executor=None) -> dict:
    """An intent as the page sees it (CONTRACTS.md section 9.3), with available and missing."""
    missing = None
    reg = registry if registry is not None else getattr(executor, "registry", None)
    plug = intent.get("plugin")  # {id, name} for an intent a plugin brought, whose own steps only that plugin runs
    if reg is not None or executor is not None:
        if plug:
            missing = plugin_missing(plug, reg, executor)
        ready = executor.ready() if executor is not None and hasattr(executor, "ready") else None
        for step in intent["steps"] if missing is None else []:
            op, named = step["op"], step.get("plugin")
            serving = [p for p in _serving(op, reg, executor) if (p.id == named if named else _offered(p, op))]
            if not serving or (ready is not None and not any(p.id in ready for p in serving)):  # served, but by none set up here
                missing = missing_words(op)
                break
    return {"id": intent["id"], "group": intent["group"], "title": dict(intent["title"]), "about": dict(intent["about"]),
            "needs": intent["needs"], "kinds": list(intent["kinds"]), "params": [dict(p) for p in intent["params"]],
            "ops": ops_of(intent), "available": missing is None, "missing": missing, "plugin": dict(plug) if plug else None,
            "task": next((t for t in map(rg.task_of, ops_of(intent)) if t), None)}  # the kind of model it needs (the model picker)


def project_of(project, executor):
    if isinstance(project, str):
        from kakapo.project.model import ProjectError

        try:
            return executor.store.load(project)
        except ProjectError as ex:
            raise RecipeError(str(ex), 404) from None
    return project


def _selectable_step(intent):
    """Only unpinned, single-operation tasks can change provider without changing their meaning."""
    steps = intent["steps"]
    return len(steps) == 1 and not intent.get("plugin") and not steps[0].get("plugin")


def _models(intent, executor, project, ready):
    if not _selectable_step(intent):
        return []
    op = intent["steps"][0]["op"]
    candidates = [p for p in executor.candidates(op) if p.id in ready and _offered(p, op)]
    if len(candidates) < 2 and not any(p.source == "external" for p in candidates):
        return []
    return [{"id": p.id, "name": p.name} for p in candidates
            if executor.local_proposal(op, [], ready, project, requested=p.id)]


def for_project(project, clip_id, registry, executor=None, intents=None, *, include_models=False) -> list:
    """The intents that apply, as view() gives them: with a clip, those that need none and those whose kinds include
    the clip's kind; without one, those that need none. project: a Project, a project id (with executor), or None. An
    intent whose operation has no model set up is listed with available false and a plain sentence, never hidden.
    intents: default the studio's own and those of the registry's plugins (everything)."""
    intents = _all(registry, executor) if intents is None else intents
    kind = words = None
    p = project_of(project, executor) if clip_id or (include_models and project) else None
    ready = executor.ready() if include_models and executor and p else None
    if clip_id:
        if p is None or clip_id not in p.clips:
            raise RecipeError(f"This project has no clip {clip_id}.", 404)
        kind = p.clips[clip_id].kind
    out = []
    for it in intents:
        if it["needs"] == "clip" and (kind is None or kind not in it["kinds"]):
            continue
        v = view(it, registry, executor)
        if ready and v["params"] and v["available"]:
            models = _models(it, executor, p, ready)
            if len(models) > 1:
                v["models"] = models
        for q in v["params"]:  # a parameter that starts with what the clip says
            if clip_id and q.get("prefill") == "words":
                if words is None:
                    from kakapo.ops.bindings import take_words

                    words = take_words(p.clips[clip_id])
                q["value"] = words
        out.append(v)
    return out


# ---------------- a plan from an intent
def _value(p, v):
    """A parameter's value, checked against its type; None when it is empty."""
    if v is None or (isinstance(v, str) and not v.strip()):
        if p["required"]:
            raise RecipeError(f"{p['label']['en']} is needed.")
        return None
    t = p["type"]
    if t == "voice" and isinstance(v, list):
        # Structured, reviewed ranges from the shared picker. Never accept plan references here.
        if not 1 <= len(v) <= 32 or any(not isinstance(r, dict) or set(r) - {"audio", "selection", "text"}
                                        or not isinstance(r.get("audio"), str) or not isinstance(r.get("selection"), dict)
                                        or not isinstance(r.get("text", ""), str) for r in v):
            raise RecipeError("Choose a recording for each voice reference.")
        return v
    if t == "number":
        try:
            return float(v) if not isinstance(v, bool) else None
        except (TypeError, ValueError):
            raise RecipeError(f"{p['label']['en']} must be a number.") from None
    if not isinstance(v, str):
        raise RecipeError(f"{p['label']['en']} must be text.")
    v = v.strip() if t != "longtext" else v
    if t == "lang" and not LANG_RE.match(v):
        raise RecipeError(f"{p['label']['en']} must be a language code, like en or zh.")
    if t in ("choice", "lang") and p.get("choices") and v not in p["choices"]:
        raise RecipeError(f"{p['label']['en']} must be one of {', '.join(map(str, p['choices']))}.")
    return v


def _empty(v):
    return v is None or v == "" or v == [] or v == {}


def fill(value, clip, values):
    """A template value with "$clip" and "$<name>" replaced (see the module's docstring); empty values left out."""
    if isinstance(value, str):
        if value == "$clip":
            return clip
        if value.startswith("$") and value[1:] in values:
            return values[value[1:]]
        return value
    if isinstance(value, dict):
        if "step" in value:
            return dict(value)
        out = {k: fill(v, clip, values) for k, v in value.items()}
        return {k: v for k, v in out.items() if not _empty(v)}
    if isinstance(value, list):
        return [x for x in (fill(v, clip, values) for v in value) if not _empty(x)]
    return value


class _Words(dict):
    def __missing__(self, key):
        return "{" + key + "}"


LANGUAGE_NAMES = {  # code -> its name in English and in Chinese, for the sentences a plan is shown with
    "en": ("English", "英语"), "zh": ("Chinese", "中文"), "yue": ("Cantonese", "粤语"), "ja": ("Japanese", "日语"),
    "ko": ("Korean", "韩语"), "fr": ("French", "法语"), "de": ("German", "德语"), "es": ("Spanish", "西班牙语"),
    "it": ("Italian", "意大利语"), "pt": ("Portuguese", "葡萄牙语"), "ru": ("Russian", "俄语"), "ar": ("Arabic", "阿拉伯语"),
    "hi": ("Hindi", "印地语"), "th": ("Thai", "泰语"), "vi": ("Vietnamese", "越南语"), "id": ("Indonesian", "印尼语"),
    "tr": ("Turkish", "土耳其语"), "nl": ("Dutch", "荷兰语"), "pl": ("Polish", "波兰语"),
}


def _what(words, values, languages=()):
    """A step's sentence in each language, with the parameters filled in; a parameter that is a language (its name in
    `languages`) is shown by its name in the sentence's own language, not by its code."""
    out = {}
    for lang, text in words.items():
        shown = _Words()
        for k, v in values.items():
            names = LANGUAGE_NAMES.get(str(v)) if k in languages else None
            shown[k] = (names[1 if lang == "zh" else 0] if names else
                        "" if v is None else (f"{v:g}" if isinstance(v, float) else str(v)))
        out[lang] = text.format_map(shown)
    return out


def expand(intent, clip_id, params):
    """Bind user-facing values once. Callers may link a later input to an earlier output before validation."""
    values = {q["name"]: _value(q, params.get(q["name"], q.get("default"))) for q in intent["params"]}
    steps = []
    for template in intent["steps"]:
        step = {"op": template["op"]}
        for key in ("plugin", "clip"):
            if key in template:
                value = fill(template[key], clip_id, values)
                if not _empty(value):
                    step[key] = value
        step["args"] = fill(template.get("args", {}), clip_id, values)
        voice = step["args"].get("voice")
        if isinstance(voice, dict) and isinstance(voice.get("refs"), list):
            voice["refs"] = [ref for group in voice["refs"] for ref in (group if isinstance(group, list) else [group])]
        steps.append(step)
    return steps, values


def plan(intent_id, project, clip_id, params, executor, intents=None, track=None, *, local_only=False, model=None) -> dict:
    """The plan an intent becomes for a project (a Project or its id) and a clip (None for an intent that needs none),
    with its preview; nothing runs.
    {"plan": [step, …], "preview": [{what {en, zh}, op, model {id, name} | null, why {en, zh} | null,
     missing {en, zh} | null}], "runnable": bool, "problem": {en, zh} | null}
    runnable: every step has a model and the executor would queue the plan (problem says why not). RecipeError for an
    unknown intent (404), a clip that does not fit it, or a parameter that is not right.
    local_only: resolve automatic providers using the local catalogue and check the exact previewed models.
    track: the id of the track what is made goes on, for an intent that needs no clip (a chapter's own Music track,
    say); without it each step makes its own new track, as its binding says.
    An intent a plugin brought whose plugin is not set up is planned all the same and is not runnable: its sentence is
    the problem."""
    intents = _all(None, executor) if intents is None else intents
    it = next((x for x in intents if x["id"] == intent_id), None)
    if it is None:
        raise RecipeError(f"There is no intent called {intent_id}.", 404)
    p = project_of(project, executor)
    params = params or {}
    if not isinstance(params, dict):
        raise RecipeError("The parameters are an object of names and values.")
    if it["needs"] == "clip":
        if not clip_id:
            raise RecipeError(f"Choose a clip to {it['title']['en'].rstrip('.…').lower()}.")
        c = p.clips.get(clip_id)
        if c is None:
            raise RecipeError(f"This project has no clip {clip_id}.", 404)
        if c.kind not in it["kinds"]:
            raise RecipeError(f"{it['title']['en'].rstrip('.…')} works on {' or '.join(it['kinds'])} clips, not on a {c.kind} clip.")
    else:
        clip_id = None
    if track is not None and (not isinstance(track, str) or not any(t.id == track for t in p.tracks)):
        raise RecipeError(f"This project has no track {track}.", 404)
    steps, values = expand(it, clip_id, params)
    if model is not None:
        if not isinstance(model, str) or not model or not _selectable_step(it):
            raise RecipeError("Choose a model offered for this task.")
        step = steps[0]
        op = step["op"]
        candidate = executor.registry.get(model)
        ready = executor.ready()
        if (model not in ready or not candidate or not candidate.manifest.serves(op) or not _offered(candidate, op)
                or not executor.local_proposal(op, executor.binding(op).needs(step, p), ready, p, requested=model)):
            raise RecipeError("This model is unavailable for these settings. Choose another model or Auto.")
        step["plugin"] = model
    languages = {q["name"] for q in it["params"] if q.get("type") == "lang"}
    preview = []
    plug = it.get("plugin")
    gone = plugin_missing(plug, executor.registry, executor) if plug else None
    for step, s in zip(steps, it["steps"], strict=True):
        if track and it["needs"] == "none" and "clip" not in step:
            step["args"].setdefault("track", track)
        binding = executor.binding(step["op"])
        if local_only and binding and not step.get("plugin"):
            choice = executor.local_proposal(binding.op, binding.needs(step, p), executor.ready(), p)
            plugin = choice.plugin.using(choice.variant) if choice else None
            why, missing = (choice.reason, None) if choice else (None, choice.reason)
        else:
            plugin, why, missing = executor.choice(step, p)
        if plugin is not None and missing is None and plugin.id not in executor.ready():  # its run would fail until it is set up
            missing = plugin_missing({"id": plugin.id, "name": plugin.name}, executor.registry, executor)
        if gone and step.get("plugin") == plug["id"]:
            why, missing = None, missing or gone
        preview.append({"what": _what(s["what"], values, languages), "op": executor.binding(s["op"]).op if executor.binding(s["op"]) else s["op"],
                        "model": {"id": plugin.id, "name": plugin.name} if plugin is not None else None,
                        "why": why, "missing": missing, "task": rg.task_of(s["op"])})
    problem = next((x["missing"] for x in preview if x["missing"]), None)
    if problem is None:
        from kakapo.runtime.executor import PlanError

        try:
            checked = [dict(step, plugin=row["model"]["id"]) for step, row in zip(steps, preview, strict=True)] if local_only else steps
            executor.check(p.id, checked)
        except PlanError as ex:
            problem = {"en": ex.message, "zh": ex.message}
    return {"plan": steps, "preview": preview, "runnable": problem is None, "problem": problem}
