"""RunState: the one object passed through the pipeline (ADR-006).

Each stage reads what it needs and returns its own contract, and the
pipeline stores that result on the state. The state is mutable and the
contracts inside it are frozen.
"""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from analyst_auditor.config import ToolMode
from analyst_auditor.contracts.answer import FinalAnswer
from analyst_auditor.contracts.audit import AuditReport
from analyst_auditor.contracts.claims import QuoteLockResult
from analyst_auditor.contracts.evidence import PlanDraft, Retrieval, SearchResponse, Source
from analyst_auditor.contracts.spec import QuestionSpec


class RunState(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    run_id: str = Field(default_factory=lambda: uuid4().hex)
    question: str
    # "user" for normal use, "eval:<run_id>" so eval questions don't share memory.
    scope: str = "user"
    mode: ToolMode = "live"
    started_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    spec: QuestionSpec | None = None
    plan: PlanDraft | None = None
    searches: list[SearchResponse] = Field(default_factory=list)
    sources: list[Source] = Field(default_factory=list)
    retrieval: Retrieval | None = None
    quote_lock: QuoteLockResult | None = None
    audit: AuditReport | None = None
    answer: FinalAnswer | None = None
