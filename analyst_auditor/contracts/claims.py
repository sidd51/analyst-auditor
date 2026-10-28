"""ANALYST + QUOTE-LOCK: drafts from the model, claims Python accepts."""

from __future__ import annotations

from pydantic import Field, model_validator

from analyst_auditor.contracts.common import Contract, FieldKey, LLMOutput, NonEmpty


class DraftClaim(LLMOutput):
    entity: NonEmpty
    field_key: FieldKey
    text: NonEmpty = Field(description="One atomic factual statement.")
    quote: NonEmpty = Field(description="Exact words copied from the passage.")
    passage_id: NonEmpty
    period: str | None = Field(default=None, description="Date or window the passage states.")


class DraftUnanswered(LLMOutput):
    entity: NonEmpty
    field_key: FieldKey
    reason: NonEmpty


class AnalystDraft(LLMOutput):
    claims: list[DraftClaim] = Field(default_factory=list)
    unanswered: list[DraftUnanswered] = Field(default_factory=list)


class QuoteSpan(Contract):
    """Where quote-lock found the quote, as offsets into the source text."""

    passage_id: str
    char_start: int = Field(ge=0)
    char_end: int

    @model_validator(mode="after")
    def check_order(self) -> QuoteSpan:
        if self.char_end <= self.char_start:
            raise ValueError("char_end must be after char_start")
        return self


class Claim(Contract):
    """A draft that passed quote-lock. Still unverified until the Auditor runs."""

    claim_id: str
    entity: str
    field_key: FieldKey
    text: str
    quote: str
    source_id: str
    url: str
    # None only when the quote_lock feature is off (ablation runs).
    span: QuoteSpan | None = None
    period: str | None = None


class DroppedDraft(Contract):
    draft: DraftClaim
    reason: str


class QuoteLockResult(Contract):
    kept: list[Claim] = Field(default_factory=list)
    dropped: list[DroppedDraft] = Field(default_factory=list)
