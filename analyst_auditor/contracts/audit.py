"""AUDITOR + CODE GATE: an independent verdict for each claim."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from analyst_auditor.contracts.common import Contract, LLMOutput, NonEmpty, Verdict


class AuditItemDraft(LLMOutput):
    """One (claim, refetched source) judgment.

    The Auditor sees the claim text, never the Analyst's quote, and has to
    bring its own evidence_quote from the page.
    """

    claim_id: NonEmpty
    source_id: NonEmpty
    support: Literal["support", "silent", "conflict"]
    evidence_quote: str = Field(description="Exact words from the page. Empty if silent.")
    reason: NonEmpty


class AuditDraft(LLMOutput):
    items: list[AuditItemDraft] = Field(default_factory=list)


class ClaimAudit(Contract):
    """Final verdict after the code gate checked the evidence quote."""

    claim_id: str
    verdict: Verdict
    reason: str
    evidence_quote: str = ""
    # False means the quote wasn't in the visible page text, so the code gate
    # forced UNSUPPORTED (fail closed).
    quote_verified: bool = False
    model: str = ""


class AuditReport(Contract):
    verdicts: list[ClaimAudit] = Field(default_factory=list)
    urls_refetched: list[str] = Field(default_factory=list)
    urls_unavailable: list[str] = Field(default_factory=list)
