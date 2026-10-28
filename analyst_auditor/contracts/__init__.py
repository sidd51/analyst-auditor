"""Typed contracts between stages, one module per stage.

Synthesizer (P7/D1), memory (P8/D3) and corroboration (P10/D7) contracts
are added in their phases, once those decisions are taken.
"""

from analyst_auditor.contracts.answer import AnswerLine, DisputedLine, FinalAnswer, MissingLine
from analyst_auditor.contracts.audit import AuditDraft, AuditItemDraft, AuditReport, ClaimAudit
from analyst_auditor.contracts.claims import (
    AnalystDraft,
    Claim,
    DraftClaim,
    DraftUnanswered,
    DroppedDraft,
    QuoteLockResult,
    QuoteSpan,
)
from analyst_auditor.contracts.common import Contract, LLMOutput, Verdict
from analyst_auditor.contracts.evidence import (
    FetchResult,
    Passage,
    PlanDraft,
    PlannedQuery,
    Retrieval,
    SearchHit,
    SearchResponse,
    SkippedUrl,
    Source,
)
from analyst_auditor.contracts.run import RunState
from analyst_auditor.contracts.spec import (
    EntityRef,
    Listing,
    PagePolicy,
    Period,
    QuestionSpec,
    RequiredField,
    RowField,
    Selection,
    SpecDraft,
)

__all__ = [
    "AnalystDraft", "AnswerLine", "AuditDraft", "AuditItemDraft", "AuditReport",
    "Claim", "ClaimAudit", "Contract", "DisputedLine", "DraftClaim",
    "DraftUnanswered", "DroppedDraft", "EntityRef", "FetchResult", "FinalAnswer", "Listing", "LLMOutput",
    "MissingLine", "PagePolicy", "Period", "Passage", "PlanDraft", "PlannedQuery",
    "QuestionSpec", "QuoteLockResult", "QuoteSpan", "RequiredField", "Retrieval", "RowField",
    "RunState", "SearchHit", "SearchResponse", "Selection", "SkippedUrl", "Source", "SpecDraft",
    "Verdict",
]
