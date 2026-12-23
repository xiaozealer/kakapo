"""Licence and rights as data the studio acts on (docs/LICENSING.md).

These are engineering rules about recorded licence facts, not legal advice.

A project has a policy (`personal`, `commercial-safe`, `hosted`). Every clip's chosen take is checked against it, and so
is everything the take was made from (its `inputs`, transitively: a clip cloned from a voice designed by a
non-commercial model is caught). Two kinds of fact are checked:

- **The model's licence**, for an artifact a model made (origin `made`): the same rule `select.allowed` applies when
  choosing a model, so choosing and checking cannot disagree. A `legacy` record that names its model (a book's
  narration copied into a project) counts as made by that model: the manifest's licence when the registry knows it,
  otherwise an unknown licence no one has verified. Its rights cannot be stated (set_rights refuses).
- **The rights to a recording**, for an artifact that came from outside (origin `imported`) or from before provenance
  was kept (`legacy`): the record's `rights` object, `{"basis": "mine" | "licensed" | "consent" | "unknown", "note",
  "attested"}`. Missing means `unknown`. Under `commercial-safe` and `hosted`, unknown is a finding.
- An artifact opened from someone else's archive (its record `received`, project/archive.py) has both checks: the model
  its record names can only restrict it (nothing here can check that claim), and its rights must be stated here.

A third fact is the **basis a voice is used on**: a clip spoken in a voice of the bank (its payload's `voice.name`, else
its take record's `args.voice`) was made from someone's recorded voice, and the bank keeps, per voice, the same
`rights` object (tts/banks.py). A voice whose basis is not stated is a finding under the same policies, as an
unstated recording is; a designed voice has none to state.

    report = check_project(project, store)          # store: an ArtifactStore, or {key: record}
    report["ok"], report["findings"]
    summary(project, store)                         # which models made what, and what it may be used for

Attestations (`attested`) are strings: a plugin id (the user attests that they meet that model's licence conditions, as
`select.choose` takes them) or `<plugin id>:<condition>` for one named condition of its `[licence] conditions`; when
every named condition is attested, the plugin counts as attested. A project keeps its own in `attested`
([{"condition": …, "attested": <ISO time>}]), which check_project reads when none are given.
"""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field

from kakapo.project.artifacts import now_iso
from kakapo.project.attestations import attest as attest
from kakapo.project.attestations import project_attested
from kakapo.project.attestations import withdraw as withdraw
from kakapo.runtime.manifest import Licence
from kakapo.runtime.select import POLICIES, POLICY_WORDS, allowed
from kakapo.storage import write_json

NOT_ADVICE = {"en": "These are engineering rules about recorded licence facts, not legal advice.",
              "zh": "这些是基于已记录的许可信息的工程规则，不是法律意见。"}
BASES = ("mine", "licensed", "consent", "unknown")

# What each policy requires of a licence record. `attest` names the facts whose `conditional` value an attestation can
# lift. This table describes select.allowed, which is the rule actually applied (one rule for choosing and checking).
REQUIRES = {
    "personal": {"commercial_use": None, "outputs": None, "hosted_service": None, "verified": False, "rights": False,
                 "attest": ()},
    "commercial-safe": {"commercial_use": "yes", "outputs": "unrestricted", "hosted_service": None, "verified": True,
                        "rights": True, "attest": ("commercial_use", "outputs")},
    "hosted": {"commercial_use": "yes", "outputs": "unrestricted", "hosted_service": "yes", "verified": True,
               "rights": True, "attest": ("commercial_use", "outputs", "hosted_service")},
}

RULES = {
    # rule: (en, zh) of the reason; {model} is the model's name
    "commercial-use-no": ("{model}'s licence does not allow commercial use.", "{model} 的许可不允许商用。"),
    "outputs-non-commercial": ("{model}'s licence allows what it makes to be used only non-commercially.",
                               "{model} 的许可规定它生成的内容只能用于非商业用途。"),
    "outputs-restricted": ("{model}'s licence puts conditions on what it makes that the studio cannot check.",
                           "{model} 的许可对它生成的内容附加了工作室无法核对的条件。"),
    "hosted-no": ("{model}'s licence does not allow it to be run as a service for others.", "{model} 的许可不允许作为服务提供给他人。"),
    "condition-not-attested": ("{model}'s licence allows this only under a condition you have not yet said you meet.",
                               "{model} 的许可只在满足某个条件时允许这样使用，而你还没有确认满足该条件。"),
    "unverified": ("No one has yet checked {model}'s licence for the registry, so it counts as non-commercial.",
                   "{model} 的许可还没有人为注册表核对过，所以按非商用处理。"),
    "rights-unknown": ("Say whose recording this is before using it commercially.", "请先说明这段录音属于谁，再将其用于商业用途。"),
    "voice-rights-unknown": ("Say on what basis you use this voice before using it commercially.",
                             "请先说明你凭什么使用这个声音，再将其用于商业用途。"),
    "rights-unknown-input": ("Say whose recording this is before using what was made from it commercially.",
                             "请先说明这段录音属于谁，再将用它做出的内容用于商业用途。"),
}


@dataclass(frozen=True)
class Finding:
    """One reason a clip may not be used as the policy asks."""
    rule: str                        # a key of RULES
    policy: str
    artifact: str                    # the artifact the fact belongs to (the take itself, or one it was made from)
    artifact_name: str = ""
    plugin: str | None = None        # the model that made `artifact`, when a model did
    model: str | None = None         # its name
    via: str = "direct"              # direct: the take itself | input: something the take was made from | voice: its voice
    voice: str | None = None         # the bank voice the clip is spoken in (rule voice-rights-unknown)
    clip: str | None = None
    clip_name: str = ""
    take: str | None = None
    message: dict = field(default_factory=dict)   # {"en", "zh"}: the whole sentence for the page
    next: tuple = ()                 # what the user can do: ({"action": remake|policy|attest|rights, "en", "zh", …}, …)

    def to_dict(self) -> dict:
        d = dataclasses.asdict(self)
        d["next"] = [dict(x) for x in self.next]
        return d


# ---------------- reading records
def _rec(artifacts, key):
    if not key:
        return None
    if isinstance(artifacts, dict):
        return artifacts.get(key)
    try:
        return artifacts.record(key)
    except KeyError:
        return None


def _manifests(plugins) -> dict:
    out = {}
    for p in plugins or ():
        m = getattr(p, "manifest", p)
        out[m.id] = m
    return out


class _Shim:
    """What select.allowed reads of a manifest: an id and a Licence."""

    def __init__(self, pid, name, licence):
        self.id, self.name, self.licence = pid, name, licence


def made_by(record) -> str | None:
    """The model a record names as having made it, or None for a recording. A `made` record names it; so may a
    `legacy` one (made before provenance was kept, e.g. a book's narration copied into a project), and then a model made
    it all the same: its licence is the model's, not something the user can declare."""
    if not record or not record.get("plugin") or record.get("origin") not in ("made", "legacy", None):
        return None
    return str(record["plugin"])


def _norm(s) -> str:
    return "".join(ch for ch in str(s or "").lower() if ch.isalnum())


def _named(name, manifests) -> object | None:
    """The manifest a legacy record's model name stands for: its id, its catalogue id, or a name that starts with its
    catalogue id or name ("Drama3-mlx-4bit" is fishaudio.drama3, "IndexTTS-2.0" is indexteam.indextts2)."""
    if name in manifests:
        return manifests[name]
    n = _norm(name)
    for m in manifests.values():
        cat = (getattr(m, "catalogue", None) or {}).get("id")
        if cat and name == cat:
            return m
    for m in manifests.values():
        cat = (getattr(m, "catalogue", None) or {}).get("id")
        for word in (_norm(cat), _norm(m.name)):
            if len(word) >= 4 and n.startswith(word):
                return m
    return None


def licence_of(record, plugins=None) -> _Shim | None:
    """The licence facts of the model that made an artifact, or None when no model made it. The registry's manifest is
    used when `plugins` holds it (it knows `verified`); otherwise the facts stored in a made record's `licence`. A legacy
    record that names a model the registry does not know has an unknown licence that no one has verified."""
    named = made_by(record)
    if named is None:
        return None
    pid = named.split("@", 1)[0]  # the executor records "<id>@<version>"; attestations and manifests go by id
    manifests = _manifests(plugins)
    if record.get("origin") == "made":
        m = manifests.get(pid)
    else:
        m = _named(pid, manifests)
    if m is not None:
        return _Shim(m.id, m.name, m.licence)
    if record.get("origin") != "made":
        return _Shim(pid, pid, Licence(weights="", commercial_use="conditional", outputs="conditional",
                                       verified=False, hosted_service="", conditions=()))
    lic = record.get("licence") or {}
    return _Shim(pid, lic.get("name") or pid, Licence(
        weights=str(lic.get("weights", "")), commercial_use=str(lic.get("commercial_use", "no")),
        outputs=str(lic.get("outputs", "non-commercial")),
        verified=lic.get("verified") is True, hosted_service=str(lic.get("hosted_service", "")),
        conditions=tuple(lic.get("conditions") or ())))


def rights_of(record, artifacts=None) -> dict:
    """The rights object of an imported or legacy artifact: its own when stated, else the first stated one among what
    it was extracted from (the audio of an imported video shares the video's), else unknown."""
    seen, todo = set(), [record]
    while todo:
        r = todo.pop(0)
        if not r or r.get("key") in seen:
            continue
        seen.add(r.get("key"))
        rights = r.get("rights")
        if isinstance(rights, dict) and rights.get("basis") in BASES and rights["basis"] != "unknown":
            return dict(rights)
        if artifacts is not None:
            todo.extend(_rec(artifacts, k) for k in r.get("inputs") or [])
    return {"basis": "unknown", "note": "", "attested": None}


def _attested_set(attested) -> set:
    out = set()
    for a in attested or ():
        if isinstance(a, dict):
            a = a.get("condition")
        if isinstance(a, str) and a:
            out.add(a)
    return out


def _lifted(shim, attested: set) -> bool:
    """Whether the user has attested to this model's conditions: its id, or every named condition."""
    if shim.id in attested:
        return True
    conds = shim.licence.conditions
    return bool(conds) and all(f"{shim.id}:{c}" in attested for c in conds)


def _condition_key(shim) -> str:
    conds = shim.licence.conditions
    return f"{shim.id}:{conds[0]}" if len(conds) == 1 else shim.id


def _rule_for(lic: Licence, policy: str) -> str:
    """Why a licence fails a policy, most telling reason first."""
    if lic.commercial_use == "no":
        return "commercial-use-no"
    if lic.outputs == "non-commercial":
        return "outputs-non-commercial"
    if policy == "hosted" and lic.hosted_service in ("no", ""):
        return "hosted-no"
    if lic.outputs not in ("unrestricted", "conditional"):
        return "outputs-restricted"
    if not lic.verified:
        return "unverified"
    return "condition-not-attested"


def _check_policy(policy):
    if policy not in POLICIES:
        raise ValueError(f"the licence policy must be one of {', '.join(POLICIES)}, not {policy!r}")


# ---------------- what the user can do next
def _words(policy):
    return POLICY_WORDS.get(policy, (policy, policy))


def _next_steps(rule, policy, shim, record, attested) -> tuple:
    en, zh = _words(policy)
    out = []
    if rule.startswith("rights-unknown"):
        out.append({"action": "rights", "artifact": record.get("key"),
                    "en": f"Say whose recording {record.get('name') or 'this'} is: yours, licensed, or used with consent.",
                    "zh": f"说明 {record.get('name') or '这段录音'} 属于谁：你自己的、已获授权的，或经本人同意使用的。"})
    else:
        out.append({"action": "remake",
                    "en": f"Make this clip again with a model the {en} setting allows.",
                    "zh": f"用“{zh}”设置允许的模型重新生成这个片段。"})
        if shim is not None and not _lifted(shim, attested) and allowed(shim, policy, {shim.id}):
            key = _condition_key(shim)
            out.append({"action": "attest", "condition": key,
                        "en": f"Attest that you meet the conditions of {shim.name}'s licence ({key}).",
                        "zh": f"确认你满足 {shim.name} 许可的条件（{key}）。"})
    pen, pzh = _words("personal")
    out.append({"action": "policy", "policy": "personal",
                "en": f"Set the project to {pen} use, if what it makes is only for you.",
                "zh": f"如果作品只供自己使用，把项目设为“{pzh}”。"})
    return tuple(out)


def _voice_step(voice) -> dict:
    return {"action": "voice", "voice": voice,
            "en": f"Say on what basis you use the voice {voice}: yours, licensed, or used with the speaker's consent.",
            "zh": f"说明你凭什么使用声音 {voice}：你自己的、已获授权的，或经说话人同意使用的。"}


# ---------------- the voices clips are spoken in
def bank_voices(artifacts) -> dict:
    """{voice: rights} of the workspace's bank in use (tts/banks.py), when `artifacts` is an ArtifactStore; else {}."""
    ws = getattr(artifacts, "workspace", None)
    if ws is None:
        return {}
    from kakapo.tts import banks

    try:
        return banks.rights(str(ws), banks.active(str(ws)))
    except (OSError, ValueError):
        return {}


def voice_of(clip, artifacts) -> str:
    """The bank voice a clip is spoken in: its payload's voice name, else its take record's args.voice (a book's line
    copied into a project keeps it there), else ""."""
    v = (getattr(clip, "payload", None) or {}).get("voice")
    name = v.get("name") if isinstance(v, dict) else v
    if not name and clip.take:
        a = ((_rec(artifacts, clip.take) or {}).get("args") or {}).get("voice")
        name = a.get("name") if isinstance(a, dict) else a
    return name if isinstance(name, str) else ""


# ---------------- checking
def check_artifact(record, policy, attested=(), plugins=None) -> Finding | None:
    """The finding for one artifact's own facts under `policy`, or None when they pass. Only the record itself is
    looked at (not its inputs; check_project walks those). The finding names no clip yet."""
    _check_policy(policy)
    if not record or policy == "personal":
        return None
    attested = _attested_set(attested)
    shim = licence_of(record, plugins)
    if shim is not None:
        if not allowed(shim, policy, {shim.id} if _lifted(shim, attested) else ()):
            rule = _rule_for(shim.licence, policy)
            en, zh = RULES[rule]
            return Finding(rule=rule, policy=policy, artifact=record.get("key"), artifact_name=record.get("name") or "",
                           plugin=shim.id, model=shim.name, message={"en": en.format(model=shim.name), "zh": zh.format(model=shim.name)},
                           next=_next_steps(rule, policy, shim, record, attested))
        if not record.get("received"):
            return None
    # a record from someone else's archive (project/archive.py): what it says made the audio cannot be checked here, so
    # a model it names only restricts it, and whose recording it is must be stated as for any recording brought in
    if record.get("received") or record.get("origin") in ("imported", "legacy") or record.get("origin") is None:
        if not REQUIRES[policy]["rights"]:
            return None
        rights = record.get("rights")
        if isinstance(rights, dict) and rights.get("basis") in BASES and rights["basis"] != "unknown":
            return None
        en, zh = RULES["rights-unknown"]
        return Finding(rule="rights-unknown", policy=policy, artifact=record.get("key"), artifact_name=record.get("name") or "",
                       message={"en": en, "zh": zh}, next=_next_steps("rights-unknown", policy, None, record, attested))
    return None


def _sources(key, artifacts, transitive) -> list:
    """What a take's check looks at: the take, then what it was made from (all of it when transitive, else its direct
    inputs). The inputs of an imported artifact are not followed: it is one recording, and rights_of reads them."""
    out, seen, frontier = [key], {key}, [key]
    while frontier:
        nxt = []
        for k in frontier:
            r = _rec(artifacts, k)
            if not r or r.get("origin") == "imported":
                continue
            for i in r.get("inputs") or []:
                if i not in seen:
                    seen.add(i)
                    out.append(i)
                    nxt.append(i)
        frontier = nxt if transitive else []
    return out


def _clips(project):
    for t in project.tracks:
        for cid in t.clips:
            c = project.clips.get(cid)
            if c is not None:
                yield c


def _check(project, artifacts, policy, attested, plugins, transitive, voices=None) -> list:
    findings = []
    for c in _clips(project):
        key = c.take
        if not key:
            continue
        voice = voice_of(c, artifacts)
        if REQUIRES[policy]["rights"] and voice and (voices or {}).get(voice, {}).get("basis") == "unknown":
            en, zh = RULES["voice-rights-unknown"]
            name = c.name or c.id
            findings.append(Finding(
                rule="voice-rights-unknown", policy=policy, artifact=key, via="voice", voice=voice, clip=c.id, clip_name=c.name,
                take=key, message={"en": f"Clip {name} is spoken in the voice {voice}, whose basis no one has stated. {en}",
                                   "zh": f"片段 {name} 用的是声音 {voice}，还没有人说明使用它的依据。{zh}"},
                next=(_voice_step(voice), _next_steps("rights-unknown", policy, None, {}, ())[-1])))
        for k in _sources(key, artifacts, transitive):
            rec = _rec(artifacts, k)
            if rec is None:
                rec = {"key": k, "origin": "legacy", "name": ""}  # no record: nothing says what made it
            if (rec.get("origin") in ("imported", "legacy") and made_by(rec) is None
                    and rights_of(rec, artifacts)["basis"] != "unknown"):
                continue
            f = check_artifact(rec, policy, attested, plugins)
            if f is None:
                continue
            via = "direct" if k == key else "input"
            if via == "input" and f.rule == "rights-unknown":
                en, zh = RULES["rights-unknown-input"]
                f = dataclasses.replace(f, rule="rights-unknown-input")
            else:
                en, zh = f.message["en"], f.message["zh"]
            name = c.name or c.id
            src = f.artifact_name or k[:12]
            if via == "direct" and f.model:
                lead = (f"Clip {name} was made by {f.model}.", f"片段 {name} 由 {f.model} 生成。")
            elif f.model:
                lead = (f"Clip {name} was made from {src}, which {f.model} made.", f"片段 {name} 是用 {src} 做的，而 {src} 由 {f.model} 生成。")
            elif via == "direct":
                lead = (f"Clip {name} is a recording whose rights no one has stated.", f"片段 {name} 是一段没有说明权利归属的录音。")
            else:
                lead = (f"Clip {name} was made from {src}, a recording whose rights no one has stated.",
                        f"片段 {name} 是用 {src} 做的，而这段录音没有说明权利归属。")
            findings.append(dataclasses.replace(
                f, via=via, clip=c.id, clip_name=c.name, take=key, message={"en": f"{lead[0]} {en}", "zh": f"{lead[1]}{zh}"}))
    return findings


def _report_message(policy, findings) -> dict:
    en, zh = _words(policy)
    if not findings:
        return {"en": f"Everything in this project may be used under the {en} setting.",
                "zh": f"这个项目里的所有内容都可以在“{zh}”设置下使用。"}
    n = len({f.clip for f in findings})
    return {"en": f"{n} clip{'s' if n != 1 else ''} may not be used under the {en} setting.",
            "zh": f"有 {n} 个片段不能在“{zh}”设置下使用。"}


def check_project(project, artifacts, policy=None, attested=None, plugins=None, transitive=True, voices=None) -> dict:
    """Every finding for every clip's chosen take under `policy` (default: the project's), with `attested` (default:
    the project's attestations). transitive=False checks each take and its direct inputs only (the "direct-only" rule a
    user with advice to the contrary may pick); the default is the stricter rule. voices: {voice: rights} of the bank
    voices clips may be spoken in (default: bank_voices, the workspace's bank in use).

    {"policy", "ok", "rule": "inputs" | "direct", "message": {"en","zh"}, "findings": [Finding.to_dict()], "note"}"""
    policy = policy or project.policy
    _check_policy(policy)
    if attested is None:
        attested = project_attested(project)
    if voices is None:
        voices = bank_voices(artifacts)
    findings = _check(project, artifacts, policy, attested, plugins, transitive, voices)
    return {"policy": policy, "ok": not findings, "rule": "inputs" if transitive else "direct",
            "message": _report_message(policy, findings), "findings": [f.to_dict() for f in findings], "note": dict(NOT_ADVICE)}


def summary(project, artifacts, plugins=None, transitive=True, voices=None) -> dict:
    """Which models made what in the project, what the recordings and bank voices it uses are, and what the result may
    be used for under each policy (with the project's attestations). voices: as for check_project."""
    attested = project_attested(project)
    if voices is None:
        voices = bank_voices(artifacts)
    models, sources, spoken = {}, {}, {}
    for c in _clips(project):
        key = c.take
        if not key:
            continue
        voice = voice_of(c, artifacts)
        if voice in voices:
            v = spoken.setdefault(voice, {"voice": voice, "rights": dict(voices[voice]), "clips": []})
            v["clips"].append(c.id)
        for k in _sources(key, artifacts, transitive):
            rec = _rec(artifacts, k) or {"key": k, "origin": "legacy", "name": ""}
            shim = licence_of(rec, plugins)
            if shim is not None:
                m = models.setdefault(shim.id, {
                    "plugin": shim.id, "name": shim.name,
                    "licence": {"weights": shim.licence.weights, "commercial_use": shim.licence.commercial_use,
                                "outputs": shim.licence.outputs, "hosted_service": shim.licence.hosted_service or None,
                                "verified": shim.licence.verified, "conditions": list(shim.licence.conditions)},
                    "allowed": {p: allowed(shim, p, {shim.id} if _lifted(shim, _attested_set(attested)) else ()) for p in POLICIES},
                    "clips": [], "via_inputs": []})
                bucket = m["clips"] if k == key else m["via_inputs"]
                if c.id not in bucket:
                    bucket.append(c.id)
            if (shim is None and rec.get("origin") in ("imported", "legacy")) or rec.get("received"):  # rights stated here
                s = sources.setdefault(k, {"artifact": k, "name": rec.get("name") or "", "origin": rec.get("origin"),
                                           "rights": rights_of(rec, artifacts), "clips": []})
                if c.id not in s["clips"]:
                    s["clips"].append(c.id)
    uses = {}
    for p in POLICIES:
        found = _check(project, artifacts, p, attested, plugins, transitive, voices)
        uses[p] = {"ok": not found, "clips": sorted({f.clip for f in found}), "findings": len(found),
                   "message": _report_message(p, found)}
    return {"project": project.id, "name": project.name, "policy": project.policy, "made": now_iso(),
            "rule": "inputs" if transitive else "direct", "models": sorted(models.values(), key=lambda m: m["plugin"]),
            "sources": sorted(sources.values(), key=lambda s: s["artifact"]), "voices": sorted(spoken.values(), key=lambda v: v["voice"]),
            "uses": uses,
            "attested": attested, "note": dict(NOT_ADVICE)}


# ---------------- recording what the user says
def set_rights(artifacts, key, basis, note="", when=None) -> dict:
    """Set the `rights` object of an imported (or legacy) artifact's record and return the record. ValueError, one
    plain sentence, for a basis not in BASES or an artifact a model made (one whose record names a model, legacy or
    not: its licence is the model's); KeyError when there is no such artifact."""
    if basis not in BASES:
        raise ValueError(f"The basis must be one of {', '.join(BASES)}.")
    note = str(note or "").strip()
    if len(note) > 2000:
        raise ValueError("A note can be at most 2000 letters long.")
    with artifacts._lock:
        rec = artifacts.record(key)
        if (rec.get("origin") == "made" or rec.get("plugin")) and not rec.get("received"):  # received: check_artifact
            raise ValueError("Only a recording brought into the studio has rights to state; this one was made by a model.")
        rec["rights"] = {"basis": basis, "note": note, "attested": when or now_iso()}
        write_json(artifacts.record_path(key), rec)
        return rec
