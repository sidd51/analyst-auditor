"""PLAN: QuestionSpec -> search queries.

The planner's rules (known targets, full coverage, query cap) are checked by
PlanDraft's validator with the spec as validation context, so a bad plan is
repaired by the model rather than patched by Python. Python only merges
near-duplicate queries.
"""

from __future__ import annotations

from analyst_auditor.config import Settings
from analyst_auditor.contracts import PlanDraft, PlannedQuery, QuestionSpec
from analyst_auditor.llm import StructuredLLM
from analyst_auditor.prompts import load_prompt


def plan(spec: QuestionSpec, *, llm: StructuredLLM, settings: Settings) -> PlanDraft:
    max_queries = settings.budgets.max_planner_queries
    result = llm.structured(
        name="plan",
        system=load_prompt("plan"),
        user=plan_message(spec, max_queries),
        schema=PlanDraft,
        context={"target_ids": set(spec.target_ids), "max_queries": max_queries},
    )
    return merge_duplicates(result.value)


def plan_message(spec: QuestionSpec, max_queries: int) -> str:
    d = spec.draft
    lines = [
        f"As-of date: {spec.as_of.isoformat()}",
        f"Question: {spec.question}",
        f"Question type: {d.question_type}; intent: {d.intent}; "
        f"citation required: {'yes' if d.citation_required else 'no'}",
        "Period: " + (f"{d.period.text} ({d.period.start} to {d.period.end})" if d.period else "none"),
        "Entities:",
        *([f"- {e.canonical_name} (written as \"{e.surface_form}\")" for e in d.entities] or ["- none"]),
        "Fields to fill:",
    ]
    for i, f in enumerate(d.required_fields, start=1):
        lines.append(f"- F{i} {f.entity}: {f.field_key} — {f.description}")
    if d.listing:
        count = d.listing.count or "all"
        order = f", ordered by {d.listing.order_by}" if d.listing.order_by else ""
        lines.append(f"Listing: {count} {d.listing.category}{order}. Fields for every item:")
        for i, r in enumerate(d.listing.row_fields, start=1):
            lines.append(f"- R{i} {r.field_key} — {r.description}")
    if d.selection:
        lines.append(f"Selection: find at least two competing values for {d.selection.candidates_field}; "
                     f"choose by: {d.selection.criterion}.")
    lines.append(f"Maximum queries: {max_queries}")
    return "\n".join(lines)


def merge_duplicates(draft: PlanDraft) -> PlanDraft:
    """Queries equal up to case and spacing become one, keeping every target,
    so dropping a duplicate can never leave a field uncovered."""
    merged: dict[str, PlannedQuery] = {}
    for q in draft.queries:
        text = " ".join(q.query.split())
        key = text.lower()
        if key in merged:
            kept = merged[key]
            targets = list(dict.fromkeys([*kept.targets, *q.targets]))
            merged[key] = kept.model_copy(update={"targets": targets})
        else:
            merged[key] = q.model_copy(update={"query": text})
    return PlanDraft(queries=list(merged.values()))
