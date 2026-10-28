"""SPECIFY: what the question asks, decided before any search."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import Field, model_validator

from analyst_auditor.contracts.common import Contract, FieldKey, LLMOutput, NonEmpty


class EntityRef(LLMOutput):
    """An entity as the question wrote it, plus its full name.

    Memory stores surface_form as a learned alias of canonical_name, which
    replaces v1's hardcoded alias table. Example: "WHO" -> "World Health
    Organization".
    """

    canonical_name: NonEmpty
    surface_form: NonEmpty


class RequiredField(LLMOutput):
    """One fact the answer must contain, or must report as not found."""

    entity: NonEmpty = Field(description="canonical_name of one listed entity.")
    field_key: FieldKey = Field(description="snake_case key, e.g. headquarters_city.")
    description: NonEmpty = Field(description="What counts as filling this field.")


class Selection(LLMOutput):
    """For "which of these figures is the right one" questions.

    The gate's generic rule: at least two candidate claims plus one chosen.
    """

    candidates_field: FieldKey
    criterion: NonEmpty


class SpecDraft(LLMOutput):
    """Raw specifier output."""

    entities: list[EntityRef] = Field(min_length=1)
    required_fields: list[RequiredField] = Field(min_length=1)
    question_type: Literal[
        "lookup", "comparison", "ranking", "selection", "list", "other"
    ]
    intent: Literal["fresh_research", "verify_known"] = Field(
        description="verify_known: the user wants a known fact re-checked on a live page."
    )
    citation_required: bool
    selection: Selection | None = None
    time_period: str | None = None
    required_count: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def check_consistency(self) -> SpecDraft:
        if (self.question_type == "selection") != (self.selection is not None):
            raise ValueError("selection is required exactly when question_type is 'selection'")
        names = {e.canonical_name for e in self.entities}
        unknown = {f.entity for f in self.required_fields} - names
        if unknown:
            raise ValueError(f"required_fields name unlisted entities: {sorted(unknown)}")
        keys = [(f.entity, f.field_key) for f in self.required_fields]
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate (entity, field_key) in required_fields")
        return self


class PagePolicy(Contract):
    """Copied from config.Budgets by Python. The model can't change it."""

    initial_pages: int
    wave_size: int
    page_ceiling: int


class QuestionSpec(Contract):
    """Validated spec plus the facts Python adds."""

    question: NonEmpty
    as_of: date
    draft: SpecDraft
    page_policy: PagePolicy

    @property
    def required_keys(self) -> list[tuple[str, str]]:
        """(entity, field_key) pairs: the unit of completeness and of memory lookup."""
        return [(f.entity, f.field_key) for f in self.draft.required_fields]
