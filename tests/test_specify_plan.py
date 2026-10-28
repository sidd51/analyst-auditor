"""SPECIFY and PLAN offline: validators, stage wiring, property checks, and
replay of the recorded dev-question fixtures (tests/fixtures/llm/)."""

import json
from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

from analyst_auditor.config import Settings
from analyst_auditor.contracts import PagePolicy, PlanDraft, QuestionSpec, SpecDraft
from analyst_auditor.llm import LLMResult, Usage
from analyst_auditor.stages.plan import merge_duplicates, plan, plan_message
from analyst_auditor.stages.specify import specify
from evals.spec_eval import FIXTURES, check_plan, check_spec, load_questions

AS_OF = date(2026, 10, 28)
UN = {"canonical_name": "United Nations", "surface_form": "UN"}


def draft(**overrides) -> dict:
    base = {
        "entities": [UN],
        "required_fields": [{"entity": "United Nations", "field_key": "secretary_general",
                             "description": "Current head."}],
        "question_type": "lookup", "intent": "fresh_research", "citation_required": False,
        "listing": None, "selection": None, "period": None,
    }
    return base | overrides


def listing(count=3) -> dict:
    return {"category": "countries", "count": count, "order_by": "medals",
            "row_fields": [{"field_key": "name", "description": "Country."},
                           {"field_key": "gold_medal_count", "description": "Golds."}]}


def spec_from(data: dict) -> QuestionSpec:
    return QuestionSpec(question="q", as_of=AS_OF, draft=SpecDraft.model_validate(data),
                        page_policy=PagePolicy(initial_pages=5, wave_size=4, page_ceiling=15))


class FakeLLM:
    """Validates canned payloads exactly as LLMClient would, context included."""

    def __init__(self, *payloads):
        self.payloads = list(payloads)
        self.calls = []

    def structured(self, *, name, system, user, schema, context=None, **_):
        self.calls.append({"name": name, "system": system, "user": user, "context": context})
        value = schema.model_validate(self.payloads.pop(0), context=context)
        return LLMResult(value=value, model="fake", usage=Usage(), latency_ms=0, attempts=1)


def settings() -> Settings:
    return Settings(_env_file=None, as_of_date=AS_OF)


# Spec validators: the D5 rules that replace v1's regex patches.

@pytest.mark.parametrize("overrides,error", [
    ({"required_fields": [], "listing": None}, "required_fields, a listing"),
    ({"question_type": "list"}, "needs a listing"),
    ({"listing": listing()}, "only allowed for 'list' or 'ranking'"),
    ({"question_type": "selection", "selection": {"candidates_field": "budget", "criterion": "newest"}},
     "candidates_field must be one of"),
    ({"period": {"text": "x", "start": "2026-02-01", "end": "2026-01-01"}}, "start must not be after"),
])
def test_spec_rules(overrides, error):
    with pytest.raises(ValidationError, match=error):
        SpecDraft.model_validate(draft(**overrides))


def test_listing_question_needs_no_named_entities():
    spec = spec_from(draft(entities=[], required_fields=[], question_type="ranking", listing=listing()))
    assert spec.target_ids == {"R1": "each countries: name", "R2": "each countries: gold_medal_count"}


def test_target_ids_cover_fields_and_rows():
    spec = spec_from(draft(question_type="ranking", listing=listing()))
    assert set(spec.target_ids) == {"F1", "R1", "R2"}


# Plan validation with the spec as context.

def plan_payload(*queries) -> dict:
    return {"queries": [{"query": q, "targets": t, "reason": "r"} for q, t in queries]}


CONTEXT = {"target_ids": {"F1", "F2"}, "max_queries": 3}


@pytest.mark.parametrize("queries,error", [
    ([("a", ["F1"]), ("b", ["F3"])], "unknown target ids"),
    ([("a", ["F1"]), ("b", ["F1"])], r"no query targets \['F2'\]"),
    ([("a", ["F1"]), ("b", ["F2"]), ("c", ["F1"]), ("d", ["F2"])], "use at most 3"),
])
def test_plan_rules_need_spec_context(queries, error):
    with pytest.raises(ValidationError, match=error):
        PlanDraft.model_validate(plan_payload(*queries), context=CONTEXT)
    PlanDraft.model_validate(plan_payload(*queries))  # no context: shape checks only


def test_near_duplicate_queries_count_once_against_the_cap():
    payload = plan_payload(("UN chief", ["F1"]), ("un  CHIEF", ["F2"]), ("x", ["F1"]), ("y", ["F2"]))
    PlanDraft.model_validate(payload, context=CONTEXT)


def test_merging_duplicates_keeps_every_target():
    merged = merge_duplicates(PlanDraft.model_validate(
        plan_payload(("UN  chief 2026", ["F1"]), ("un chief 2026", ["F2"]), ("other", ["F1"]))))
    assert [(q.query, q.targets) for q in merged.queries] == [
        ("UN chief 2026", ["F1", "F2"]), ("other", ["F1"])]


# Stage wiring.

def test_specify_sends_as_of_and_python_owns_page_policy():
    llm = FakeLLM(draft())
    spec = specify("  Who heads\n the UN?  ", llm=llm, settings=settings())
    assert spec.question == "Who heads the UN?" and spec.as_of == AS_OF
    assert "As-of date: 2026-10-28" in llm.calls[0]["user"]
    assert spec.page_policy == PagePolicy(initial_pages=5, wave_size=4, page_ceiling=15)
    assert "UN" in llm.calls[0]["system"]  # prompt loaded from prompts/specify.md


def test_plan_passes_spec_context_to_validation():
    spec = spec_from(draft(question_type="ranking", listing=listing()))
    llm = FakeLLM(plan_payload(("UN chief", ["F1"]), ("top countries gold medals", ["R1", "R2"])))
    plan(spec, llm=llm, settings=settings())
    assert llm.calls[0]["context"] == {"target_ids": {"F1", "R1", "R2"}, "max_queries": 4}
    message = llm.calls[0]["user"]
    assert "- F1 United Nations: secretary_general" in message
    assert "Listing: 3 countries, ordered by medals" in message and "- R2 gold_medal_count" in message


def test_plan_stage_rejects_uncovered_fields():
    spec = spec_from(draft(question_type="ranking", listing=listing()))
    with pytest.raises(ValidationError, match="no query targets"):
        plan(spec, llm=FakeLLM(plan_payload(("UN chief", ["F1"]), ("x", ["F1"]))), settings=settings())


def test_plan_message_mentions_selection_and_period():
    spec = spec_from(draft(
        required_fields=[{"entity": "United Nations", "field_key": "budget", "description": "d"}],
        question_type="selection", selection={"candidates_field": "budget", "criterion": "newest"},
        period={"text": "in 2025", "start": "2025-01-01", "end": "2025-12-31"}))
    message = plan_message(spec, 4)
    assert "competing values for budget" in message and "2025-01-01 to 2025-12-31" in message


# Property checks catch the v1 failure modes generically.

BASE_EXPECT = {"question_type": ["lookup"], "intent": "fresh_research", "citation_required": False,
               "fields": [1, 3], "selection": False, "listing": None}


def test_checks_flag_invented_citation_field():
    spec = spec_from(draft(required_fields=[
        {"entity": "United Nations", "field_key": "secretary_general", "description": "d"},
        {"entity": "United Nations", "field_key": "source_url", "description": "d"}]))
    assert any("citation field" in f for f in check_spec(spec, BASE_EXPECT))


def test_checks_flag_entity_name_inside_field_key():
    spec = spec_from(draft(required_fields=[
        {"entity": "United Nations", "field_key": "nations_budget", "description": "d"}]))
    assert any("entity name in field_key" in f for f in check_spec(spec, BASE_EXPECT))


def test_checks_period_window():
    spec = spec_from(draft(period={"text": "last two years", "start": "2023-01-01", "end": "2026-10-28"}))
    rule = {"start": "2024-10-28", "end": "2026-10-28", "tolerance_days": 3}
    assert check_spec(spec, BASE_EXPECT | {"period": rule}) == [
        "period 2023-01-01..2026-10-28, want 2024-10-28..2026-10-28 ±3d"]


def test_plan_check_requires_anchor_and_year():
    spec = spec_from(draft(period={"text": "in 2025", "start": "2025-01-01", "end": "2025-12-31"}))
    planned = PlanDraft.model_validate(plan_payload(("United Nations chief", ["F1"]), ("who runs it", ["F1"])))
    fails = check_plan(planned, spec, 4)
    assert "query names no entity or category: 'who runs it'" in fails
    assert any("period years" in f for f in fails)


# Recorded dev questions (P4 exit check).

DEV = {row["id"]: row for row in load_questions()}


def test_ten_dev_questions_cover_the_categories():
    categories = {row["category"] for row in DEV.values()}
    assert len(DEV) == 10 and {"ranking", "comparison", "selection", "list", "verify_known"} <= categories


@pytest.mark.parametrize("qid", sorted(DEV))
def test_recorded_dev_spec_and_plan_pass_checks(qid):
    path = FIXTURES / f"{qid}.json"
    if not path.exists():
        pytest.skip("not recorded yet: python -m evals.spec_eval --record")
    fixture = json.loads(path.read_text())
    s = Settings(_env_file=None, as_of_date=date.fromisoformat(fixture["as_of"]))
    llm = FakeLLM(fixture["spec"], fixture["plan"])
    spec = specify(fixture["question"], llm=llm, settings=s)
    planned = plan(spec, llm=llm, settings=s)
    assert check_spec(spec, DEV[qid]["spec_expect"]) == []
    assert check_plan(planned, spec, s.budgets.max_planner_queries) == []
