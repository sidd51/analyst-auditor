"""SPECIFY: what the question asks, decided before any search (ADR-005).

Each question shape v1 handled with regex patches has a structured,
validated slot here instead:
- named facts       -> required_fields: (entity, field_key) pairs
- "name N of X"     -> listing: {category, count, row_fields}
- "pick one figure" -> selection: {candidates_field, criterion}
- "check this"      -> intent="verify_known"; "cite a page" -> citation_required
- relative dates    -> period: ISO dates resolved against the as-of date
"""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import Field, model_validator

from analyst_auditor.contracts.common import Contract, FieldKey, LLMOutput, NonEmpty


class EntityRef(LLMOutput):
    """An entity as the question wrote it, plus its full name.

    Memory stores surface_form as a learned alias of canonical_name, which
    replaces v1's hardcoded alias table. Example: "UN" -> "United Nations".
    """

    canonical_name: NonEmpty
    surface_form: NonEmpty


class RequiredField(LLMOutput):
    """One fact the answer must contain, or must report as not found."""

    entity: NonEmpty = Field(description="canonical_name of one listed entity.")
    field_key: FieldKey = Field(description="snake_case name of the fact, e.g. headquarters_city.")
    description: NonEmpty = Field(description="What counts as filling this field.")


class RowField(LLMOutput):
    field_key: FieldKey
    description: NonEmpty


class Listing(LLMOutput):
    """The answer is N items of a category that research has to discover.

    The gate's generic rule: `count` distinct entities, each with every row field.
    """

    category: NonEmpty = Field(description="What kind of item, e.g. 'countries'.")
    count: int | None = Field(default=None, ge=1, le=20, description="N, or null for 'all'.")
    row_fields: list[RowField] = Field(min_length=1)
    order_by: str | None = Field(default=None, description="Ranking criterion, if ranked.")


class Selection(LLMOutput):
    """For "which of these figures is the right one" questions.

    The gate's generic rule: at least two candidate claims plus one chosen.
    """

    candidates_field: FieldKey
    criterion: NonEmpty


class Period(LLMOutput):
    """The time window the facts must fall in, resolved by the model against
    the as-of date that Python supplies. Python checks the result."""

    text: NonEmpty = Field(description="The period as the question states it.")
    start: date
    end: date


class SpecDraft(LLMOutput):
    """Raw specifier output. The validators are the rules; when one fails, the
    error goes back to the model in the LLM client's repair retry."""

    entities: list[EntityRef] = Field(default_factory=list)
    required_fields: list[RequiredField] = Field(default_factory=list)
    question_type: Literal["lookup", "comparison", "ranking", "selection", "list", "other"]
    intent: Literal["fresh_research", "verify_known"]
    citation_required: bool
    listing: Listing | None = None
    selection: Selection | None = None
    period: Period | None = None

    @model_validator(mode="after")
    def check_consistency(self) -> SpecDraft:
        if not self.required_fields and self.listing is None:
            raise ValueError("a spec needs required_fields, a listing, or both")
        if (self.question_type == "selection") != (self.selection is not None):
            raise ValueError("selection is required exactly when question_type is 'selection'")
        if self.question_type == "list" and self.listing is None:
            raise ValueError("question_type 'list' needs a listing")
        if self.listing is not None and self.question_type not in {"list", "ranking"}:
            raise ValueError("a listing is only allowed for 'list' or 'ranking' questions")
        names = {e.canonical_name for e in self.entities}
        unknown = {f.entity for f in self.required_fields} - names
        if unknown:
            raise ValueError(f"required_fields name unlisted entities: {sorted(unknown)}")
        keys = [(f.entity, f.field_key) for f in self.required_fields]
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate (entity, field_key) in required_fields")
        if self.selection and self.selection.candidates_field not in {f.field_key for f in self.required_fields}:
            raise ValueError("selection.candidates_field must be one of the required field_keys")
        if self.period and self.period.start > self.period.end:
            raise ValueError("period.start must not be after period.end")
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

    @property
    def target_ids(self) -> dict[str, str]:
        """Short ids the planner uses to say which fields a query targets.
        F1.. are required fields, R1.. are listing row fields."""
        ids = {f"F{i}": f"{f.entity}: {f.field_key}"
               for i, f in enumerate(self.draft.required_fields, start=1)}
        if self.draft.listing:
            ids |= {f"R{i}": f"each {self.draft.listing.category}: {r.field_key}"
                    for i, r in enumerate(self.draft.listing.row_fields, start=1)}
        return ids
