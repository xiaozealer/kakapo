"""Public preflight refusals and the limits of one assistant turn.

A refused proposal returns to the model as a result with public facts, and
the model decides what to do next with its full tool menu. Studio does not
narrow the retry to one operation or one field. Constrained repairs use the
fixed issue catalogue below; other tools opt in with ProjectError.refused and
a public reason. Worker errors and arbitrary exception text stay out of model
feedback.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Annotated

from kakapo.project.model import ProjectError

# Refused, invalid or failed results the model may recover from in one turn,
# and model decisions per turn. A repeated identical failure ends the turn sooner.
MAX_FAILURES = 6
MAX_DECISIONS = 48


class Target:
    """An address the editor resolves against saved state."""


TargetName = Annotated[str, Target]


@dataclass
class Limits:
    """One turn's allowance for failed calls and model decisions."""
    failures: int = MAX_FAILURES
    decisions: int = MAX_DECISIONS

    def take(self):
        """Count a failed call. False once the allowance is used."""
        if self.failures <= 0:
            return False
        self.failures -= 1
        return True

    def decide(self):
        """Count a model decision. False once the allowance is used."""
        if self.decisions <= 0:
            return False
        self.decisions -= 1
        return True


class Issue(Enum):
    """Fixed public reasons for a refused preflight. Values are model-facing English."""

    TARGET = "The target did not resolve to one visible item."
    EXTRA = "This optional field requires a separate choice. Omit it or ask for clarification."
    EXCLUDED = "The request excludes some of these choices."
    NO_CHANGE = "The proposed settings already match the saved state."
    POSITION = "The position is outside the available material. Use the visible range."
    DURATION = "The duration exceeds the available material."
    LEVEL = "The resulting gain must be between -60 and +24 dB."


@dataclass(frozen=True)
class TargetBatch:
    """One unresolved address in an otherwise resolved transaction."""
    index: int
    size: int


@dataclass(frozen=True)
class RecordLimits:
    """Per-record ceilings for a list field: request index -> (resolved position, maximum)."""
    control: str
    maxima: dict[int, tuple[int, float]]


class Preflight(ProjectError):
    """A correctable fact found before any effect or approval."""

    def __init__(self, message, issue, *, field=None, index=None, properties=(), allow_implicit=False,
                 choices=None, records: RecordLimits | None = None):
        super().__init__(message)
        self.issue, self.field, self.index = issue, field, index
        self.properties = properties
        self.allow_implicit = allow_implicit
        self.batch: TargetBatch | None = None
        self.choices = choices
        self.records = records

    def public(self):
        """Facts the model can act on. Only names it could already see, never draft values."""
        facts = dict(code=self.issue.name.lower(), reason=self.issue.value, detail=str(self))
        if self.field:
            facts["field"] = self.field
        if self.index is not None:
            facts["item"] = self.index
            if self.properties:
                facts["properties"] = list(self.properties)
        if self.allow_implicit:
            facts["may_omit"] = self.field
        if self.choices:
            facts["choices"] = sorted(str(choice) for choice in self.choices)[:32]
        if self.batch:
            facts.update(batch_index=self.batch.index, batch_size=self.batch.size)
        if self.records:
            facts["limits"] = [dict(item=item, position=position, property=self.records.control, maximum=maximum)
                               for item, (position, maximum) in list(self.records.maxima.items())[:64]]
        return facts


class ChoiceConflict(Preflight):
    """A typed choice list that includes options the request excludes."""

    def __init__(self, message, *, field, allowed):
        super().__init__(message, Issue.EXCLUDED, field=field)
        self.allowed = tuple(allowed)

    def public(self):
        return dict(super().public(), allowed=list(self.allowed))
