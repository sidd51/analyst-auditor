"""GATE: the deterministic answer. Python, not the model, decides `complete`."""

from __future__ import annotations

from pydantic import Field, model_validator

from analyst_auditor.contracts.common import Contract, FieldKey


class AnswerLine(Contract):
    claim_id: str
    entity: str
    field_key: FieldKey
    text: str
    urls: list[str] = Field(default_factory=list)


class MissingLine(Contract):
    entity: str
    field_key: FieldKey
    reason: str


class DisputedLine(Contract):
    claim_id: str
    entity: str
    field_key: FieldKey
    reason: str
    urls: list[str] = Field(default_factory=list)


class FinalAnswer(Contract):
    complete: bool
    accepted: list[AnswerLine] = Field(default_factory=list)
    missing: list[MissingLine] = Field(default_factory=list)
    disputed: list[DisputedLine] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_complete(self) -> FinalAnswer:
        # The invariant is in the type, so no code path can build a
        # "complete" answer that still has missing fields.
        if self.complete and self.missing:
            raise ValueError("an answer with missing fields cannot be complete")
        return self
