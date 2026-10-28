from datetime import date, datetime, timezone

import pytest
from pydantic import ValidationError

from analyst_auditor.contracts import (
    AnalystDraft,
    AuditDraft,
    Claim,
    FinalAnswer,
    MissingLine,
    PagePolicy,
    Passage,
    PlanDraft,
    QuestionSpec,
    QuoteSpan,
    RunState,
    SearchHit,
    Source,
    SpecDraft,
)

ENTITY = {"canonical_name": "World Health Organization", "surface_form": "WHO"}


def spec_draft(**overrides) -> dict:
    data = {
        "entities": [ENTITY],
        "required_fields": [{
            "entity": "World Health Organization",
            "field_key": "director_general",
            "description": "Current head of the organisation.",
        }],
        "question_type": "lookup",
        "intent": "fresh_research",
        "citation_required": False,
    }
    return data | overrides


def test_valid_spec_and_required_keys():
    draft = SpecDraft.model_validate(spec_draft())
    spec = QuestionSpec(
        question="Who heads the WHO?", as_of=date(2026, 10, 28), draft=draft,
        page_policy=PagePolicy(initial_pages=5, wave_size=4, page_ceiling=15),
    )
    assert spec.required_keys == [("World Health Organization", "director_general")]


@pytest.mark.parametrize("field_key", ["Director General", "director-general", "1st", ""])
def test_field_key_must_be_snake_case(field_key):
    bad = spec_draft()
    bad["required_fields"][0]["field_key"] = field_key
    with pytest.raises(ValidationError):
        SpecDraft.model_validate(bad)


def test_selection_required_exactly_for_selection_questions():
    with pytest.raises(ValidationError, match="selection"):
        SpecDraft.model_validate(spec_draft(question_type="selection"))
    with pytest.raises(ValidationError, match="selection"):
        SpecDraft.model_validate(spec_draft(
            selection={"candidates_field": "director_general", "criterion": "latest"}
        ))


def test_required_field_must_name_a_listed_entity():
    bad = spec_draft()
    bad["required_fields"][0]["entity"] = "Someone Else"
    with pytest.raises(ValidationError, match="unlisted entities"):
        SpecDraft.model_validate(bad)


def test_llm_drafts_reject_unknown_fields():
    # The model inventing extra keys (a v1 failure mode) is a validation error.
    with pytest.raises(ValidationError):
        SpecDraft.model_validate(spec_draft(chosen_figure_count=2))


@pytest.mark.parametrize("model", [SpecDraft, PlanDraft, AnalystDraft, AuditDraft])
def test_llm_schemas_are_closed(model):
    """Strict structured output needs additionalProperties: false on every object."""
    schema = model.model_json_schema()
    objects = [schema, *schema.get("$defs", {}).values()]
    assert all(o.get("additionalProperties") is False for o in objects)


def test_contracts_are_frozen():
    span = QuoteSpan(passage_id="p1", char_start=0, char_end=5)
    with pytest.raises(ValidationError):
        span.char_end = 9


def test_quote_span_must_have_positive_length():
    with pytest.raises(ValidationError):
        QuoteSpan(passage_id="p1", char_start=5, char_end=5)


def test_passage_offsets_match_text():
    Passage(passage_id="p1", source_id="s1", url="https://a.org", text="hello",
            char_start=10, char_end=15, estimated_tokens=2)
    with pytest.raises(ValidationError, match="len\\(text\\)"):
        Passage(passage_id="p1", source_id="s1", url="https://a.org", text="hello",
                char_start=10, char_end=12, estimated_tokens=2)


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://a.org/x", "not a url"])
def test_only_web_urls_enter_the_pipeline(url):
    with pytest.raises(ValidationError):
        SearchHit(title="t", url=url, snippet="", provider="ddgs", query="q")


def test_complete_answer_cannot_have_missing_fields():
    missing = MissingLine(entity="E", field_key="f", reason="no page said so")
    FinalAnswer(complete=False, missing=[missing])
    with pytest.raises(ValidationError, match="cannot be complete"):
        FinalAnswer(complete=True, missing=[missing])


def test_run_state_round_trips_through_json():
    state = RunState(question="Who heads the WHO?", mode="replay")
    state.sources.append(Source(
        source_id="s1", url="https://a.org", final_url="https://a.org", doc_type="html",
        ok=True, text="text", fetched_at=datetime(2026, 10, 28, tzinfo=timezone.utc),
    ))
    state.quote_lock = None
    restored = RunState.model_validate_json(state.model_dump_json())
    assert restored == state


def test_run_state_validates_assignment():
    state = RunState(question="q")
    with pytest.raises(ValidationError):
        state.answer = "not an answer"


def test_claim_span_optional_for_quote_lock_ablation():
    claim = Claim(claim_id="c1", entity="E", field_key="f", text="t", quote="q",
                  source_id="s1", url="https://a.org")
    assert claim.span is None
