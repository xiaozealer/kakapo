"""The user's licence attestations, stored with the project that they apply to."""
from kakapo.project.artifacts import now_iso


def project_attested(project) -> list:
    return list((getattr(project, "extra", None) or {}).get("attested") or [])


def attest(project, conditions, when=None) -> list:
    """Add attestations to a project (it is changed in place; the caller saves it) and return them all. Each condition
    is a plugin id or `<plugin id>:<condition>`; one already attested keeps its first date."""
    have = [a for a in project_attested(project) if isinstance(a, dict) and a.get("condition")]
    known = {a["condition"] for a in have}
    for c in conditions or ():
        c = str(c or "").strip()
        if not c or len(c) > 200:
            raise ValueError("An attestation names a plugin id or <plugin id>:<condition>.")
        if c not in known:
            have.append({"condition": c, "attested": when or now_iso()})
            known.add(c)
    project.extra["attested"] = have
    return have


def withdraw(project, conditions) -> list:
    """Remove attestations from a project (changed in place) and return those left."""
    gone = set(conditions or ())
    left = [a for a in project_attested(project) if isinstance(a, dict) and a.get("condition") not in gone]
    project.extra["attested"] = left
    return left
