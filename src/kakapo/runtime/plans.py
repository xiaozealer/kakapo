"""Plan syntax and clip references shared by HTTP, recipes and the executor.

Only the shape of a reference is knowable when queuing. Picking a clip by its
stem, name or index requires the earlier step's actual results and the current project.
"""
import copy

from kakapo.ops import bindings as ops
from kakapo.project.model import ProjectError


class PlanError(ValueError):
    """A plan the executor refuses before it starts; the message is one plain sentence, status the HTTP status."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.message, self.status = message, status


def _clip_fields(step):
    """Yield (container, key, accepts_many) for the places that can name earlier results."""
    yield step, "clip", False
    args = step.get("args") or {}
    yield args, "clip", False
    yield args, "clips", True
    voice = args.get("voice")
    if isinstance(voice, dict) and isinstance(voice.get("refs"), list):
        yield voice, "refs", True


def references(step):
    refs = []
    for obj, key, many in _clip_fields(step):
        value = obj.get(key)
        if many and isinstance(value, list):
            refs.extend(x for x in value if ops.is_ref(x))
        elif ops.is_ref(value):
            refs.append(value)
    return refs


def validate_plan(store, project_id, plan):
    """Check the plan against one project snapshot before dispatch to any runner."""
    try:
        project = store.load(project_id)
    except ProjectError as ex:
        raise PlanError(str(ex), 404) from None
    if not isinstance(plan, list) or not plan:
        raise PlanError("A plan is a list of one or more steps.")
    for i, step in enumerate(plan, 1):
        if not isinstance(step, dict) or not isinstance(step.get("op"), str) or not step["op"]:
            raise PlanError(f"Step {i} of the plan needs an op.")
        if "args" in step and not isinstance(step["args"], dict):
            raise PlanError(f"The args of step {i} must be an object.")
        if step.get("plugin") is not None and not isinstance(step["plugin"], str):
            raise PlanError(f"The plugin of step {i} must be a plugin id.")
        clip = step.get("clip")
        if clip is not None and not isinstance(clip, str) and not ops.is_ref(clip):
            raise PlanError(f"The clip of step {i} is a clip id or a reference to an earlier step.")
        if isinstance(clip, str) and clip not in project.clips:
            raise PlanError(f"This project has no clip {clip}.", 404)
        for ref in references(step):
            n, pick = ref.get("step"), ref.get("pick")
            if set(ref) - {"step", "pick"} or not isinstance(n, int) or isinstance(n, bool):
                raise PlanError(f'Step {i}: a reference to an earlier step is {{"step": n}}, with an optional "pick".')
            if not 0 <= n < i - 1:
                raise PlanError(f"Step {i}: a step can only build on a step before it, not on step {n + 1}.")
            if pick is not None and not (isinstance(pick, str) and pick) and not (
                    isinstance(pick, int) and not isinstance(pick, bool) and pick >= 0):
                raise PlanError(f"Step {i}: a pick is the name of what to use (like speech) or its number, from 0.")
    return project


def resolve(step, results, project):
    """Substitute clip ids without mutating the submitted plan or other steps."""
    step = copy.deepcopy(step)

    def clips_of(ref):
        n, pick = ref["step"], ref.get("pick")
        st = results[n]
        if st["state"] != "done":
            what = {"failed": "failed", "cancelled": "was stopped"}.get(st["state"], "did not finish")
            raise ops.StepError(f"Step {n + 1} {what}, so this step has nothing to work on.")
        made = list(st["clips"])
        if not made:
            raise ops.StepError(f"Step {n + 1} made nothing for this step to work on.")
        if pick is None:
            return made
        if isinstance(pick, int):
            if pick >= len(made):
                raise ops.StepError(f"Step {n + 1} made {len(made)} clip(s), so there is no clip number {pick + 1} to use.")
            return [made[pick]]
        want = pick.lower()
        tracks = {t.id: t for t in project.tracks}
        for test in (lambda c: str((c.payload or {}).get("stem") or "").lower() == want,
                     lambda c: c.kind.lower() == want,
                     lambda c: c.track in tracks and want in (tracks[c.track].name.lower(), tracks[c.track].kind)):
            hit = [cid for cid in made if cid in project.clips and test(project.clips[cid])]
            if hit:
                return hit
        raise ops.StepError(f"Step {n + 1} made no {pick} for this step to work on.")

    def one(ref):
        got = clips_of(ref)
        if len(got) > 1:
            raise ops.StepError(f"Step {ref['step'] + 1} made {len(got)} clips; pick the one this step should use.")
        return got[0]

    for obj, key, many in _clip_fields(step):
        value = obj.get(key)
        if ops.is_ref(value):
            obj[key] = clips_of(value) if many else one(value)
        elif many and isinstance(value, list):
            obj[key] = [cid for item in value for cid in (clips_of(item) if ops.is_ref(item) else [item])]
    return step
