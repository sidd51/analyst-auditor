"""SPECIFY: question -> QuestionSpec. One LLM call; Python adds the as-of date
and the page policy, which the model never chooses."""

from __future__ import annotations

from analyst_auditor.config import Settings
from analyst_auditor.contracts import PagePolicy, QuestionSpec, SpecDraft
from analyst_auditor.llm import StructuredLLM
from analyst_auditor.prompts import load_prompt


def specify(question: str, *, llm: StructuredLLM, settings: Settings) -> QuestionSpec:
    question = " ".join(question.split())
    if not question:
        raise ValueError("question must not be empty")
    as_of = settings.effective_as_of
    result = llm.structured(
        name="specify",
        system=load_prompt("specify"),
        user=f"As-of date: {as_of.isoformat()}\n\nQuestion:\n{question}",
        schema=SpecDraft,
    )
    budgets = settings.budgets
    return QuestionSpec(
        question=question,
        as_of=as_of,
        draft=result.value,
        page_policy=PagePolicy(
            initial_pages=budgets.initial_pages,
            wave_size=budgets.wave_size,
            page_ceiling=budgets.page_ceiling,
        ),
    )
