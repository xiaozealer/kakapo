"""One vocabulary for review results from the editor, timeline and offline evaluation."""

from __future__ import annotations

from dataclasses import dataclass, field

CONTRACT = "review/1"


@dataclass
class Review:
    """Timestamps are local to the reviewed output. The target locates it on its timeline."""

    workflow: str
    target: dict
    evidence: dict = field(default_factory=dict)
    missing: dict = field(default_factory=dict)
    uncertain: dict = field(default_factory=dict)
    models: dict = field(default_factory=dict)
    findings: list = field(default_factory=list)

    def checked(self, name, value):
        self.evidence[name] = value
        self.missing.pop(name, None)

    def require(self, name, reason):
        if name not in self.evidence:
            self.missing.setdefault(name, reason)

    def flag(self, code, check, message, *, at=None, end=None, action="ask", **evidence):
        """Use null for a file-level finding rather than pretending it occurred at 0s."""
        self.findings.append(dict(code=code, check=check, message=message, at_s=at, end_s=end,
                                  action=action, evidence=evidence))

    def result(self):
        actions = {row["action"] for row in self.findings}
        if self.missing or self.uncertain or not self.evidence:
            actions.add("ask")
        recommendation = next((a for a in ("regenerate", "repair", "ask") if a in actions), "accept")
        return dict(contract=CONTRACT, workflow=self.workflow, target=self.target, checked=list(self.evidence),
                    evidence=self.evidence, models=self.models, missing=self.missing, uncertain=self.uncertain,
                    findings=self.findings, recommendation=recommendation)
