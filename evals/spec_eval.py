"""Check SPECIFY + PLAN on the dev questions by properties, not exact output.

LLM output varies between runs: `director_general` one time,
`head_of_organization` the next. So checks assert properties a correct spec
must have (question type, intent, field counts, period window, no invented
fields) instead of comparing to a golden copy.

    python -m evals.spec_eval              # live run, prints pass/fail per question
    python -m evals.spec_eval --record     # also saves fixtures for offline pytest
    python -m evals.spec_eval --ids dev-004 dev-010
"""

from __future__ import annotations

import argparse
import json
import re
from datetime import date
from pathlib import Path
from typing import Any

from analyst_auditor.contracts import PlanDraft, QuestionSpec, SpecDraft

ROOT = Path(__file__).resolve().parents[1]
QUESTIONS = ROOT / "evals" / "datasets" / "questions.jsonl"
FIXTURES = ROOT / "tests" / "fixtures" / "llm"

CITATION_WORDS = re.compile(r"(^|_)(citation|cite|source|link|url|page|reference)(_|$)")


def load_questions(split: str = "dev") -> list[dict[str, Any]]:
    rows = [json.loads(line) for line in QUESTIONS.read_text().splitlines() if line.strip()]
    return [r for r in rows if r["split"] == split and "spec_expect" in r]


def check_spec(spec: QuestionSpec, expect: dict[str, Any]) -> list[str]:
    """Failures as readable strings; empty list means the spec passes."""
    d = spec.draft
    fails: list[str] = []

    def need(ok: bool, message: str) -> None:
        if not ok:
            fails.append(message)

    # Rules every spec must follow, whatever the question.
    for f in d.required_fields:
        need(not CITATION_WORDS.search(f.field_key), f"invented citation field {f.field_key}")
        for e in d.entities:
            for token in re.findall(r"[a-z]{4,}", f"{e.canonical_name} {e.surface_form}".lower()):
                need(token not in f.field_key.split("_"), f"entity name in field_key {f.field_key}")
    if d.question_type == "comparison" and len(d.entities) >= 2:
        keys_by_entity = {e.canonical_name: {f.field_key for f in d.required_fields if f.entity == e.canonical_name}
                          for e in d.entities}
        shared = set.intersection(*keys_by_entity.values())
        need(bool(shared), "comparison entities share no field_key")

    # Per-question expectations.
    need(d.question_type in expect["question_type"], f"question_type {d.question_type}")
    need(d.intent == expect["intent"], f"intent {d.intent}")
    need(d.citation_required == expect["citation_required"], f"citation_required {d.citation_required}")
    low, high = expect["fields"]
    need(low <= len(d.required_fields) <= high, f"{len(d.required_fields)} required fields, want {low}-{high}")
    need((d.selection is not None) == expect["selection"], f"selection {d.selection is not None}")
    if expect.get("listing") is None:
        need(d.listing is None, "unexpected listing")
    else:
        need(d.listing is not None and d.listing.count in expect["listing"]["count"],
             f"listing count {d.listing.count if d.listing else 'missing'}")
    names = " | ".join(e.canonical_name.lower() for e in d.entities)
    for wanted in expect.get("entities", []):
        need(wanted in names, f"entity {wanted!r} missing from {names!r}")
    for surface, canonical in expect.get("aliases", {}).items():
        need(any(e.surface_form.lower() == surface.lower() and canonical in e.canonical_name.lower()
                 for e in d.entities), f"alias {surface} -> {canonical} missing")
    fails += _check_period(d, expect.get("period", "unchecked"))
    return fails


def _check_period(d: SpecDraft, rule: Any) -> list[str]:
    if rule == "unchecked":
        return []
    if rule is None:
        return [] if d.period is None else [f"unexpected period {d.period.start}..{d.period.end}"]
    if d.period is None:
        return [] if rule.get("optional") else ["period missing"]
    p = d.period
    if "year" in rule:
        ok = p.start.year == p.end.year == rule["year"]
        return [] if ok else [f"period {p.start}..{p.end} not within {rule['year']}"]
    tol = rule["tolerance_days"]
    off = max(abs((p.start - date.fromisoformat(rule["start"])).days),
              abs((p.end - date.fromisoformat(rule["end"])).days))
    return [] if off <= tol else [f"period {p.start}..{p.end}, want {rule['start']}..{rule['end']} ±{tol}d"]


def check_plan(plan: PlanDraft, spec: QuestionSpec, max_queries: int) -> list[str]:
    d = spec.draft
    fails: list[str] = []
    if not 2 <= len(plan.queries) <= max_queries:
        fails.append(f"{len(plan.queries)} queries, want 2-{max_queries}")
    anchors = {t for e in d.entities
               for t in re.findall(r"[a-z0-9]{3,}", f"{e.canonical_name} {e.surface_form}".lower())}
    if d.listing:
        anchors |= set(re.findall(r"[a-z0-9]{3,}", d.listing.category.lower()))
    for q in plan.queries:
        words = set(re.findall(r"[a-z0-9]{3,}", q.query.lower()))
        if anchors and not words & anchors:
            fails.append(f"query names no entity or category: {q.query!r}")
    if d.period:
        years = {str(d.period.start.year), str(d.period.end.year)}
        if not any(y in q.query for q in plan.queries for y in years):
            fails.append(f"no query mentions the period years {sorted(years)}")
    return fails


def main(argv: list[str] | None = None) -> int:
    from datetime import datetime, timezone

    from analyst_auditor.config import load_settings
    from analyst_auditor.llm import LLMClient
    from analyst_auditor.stages.plan import plan
    from analyst_auditor.stages.specify import specify
    from analyst_auditor.tracing import JsonlSink, Tracer

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--record", action="store_true", help="Save fixtures to tests/fixtures/llm/.")
    parser.add_argument("--ids", nargs="*", help="Only these question ids.")
    args = parser.parse_args(argv)

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    passed = total_cost = 0.0
    rows = [r for r in load_questions() if not args.ids or r["id"] in args.ids]
    for row in rows:
        settings = load_settings(as_of_date=date.fromisoformat(row["as_of"]))
        sink_path = settings.trace_dir / f"spec-eval-{stamp}.jsonl"
        tracer = Tracer([JsonlSink(sink_path)])
        with tracer.trace("spec_eval", question_id=row["id"]):
            llm = LLMClient(settings, tracer)
            spec = specify(row["question"], llm=llm, settings=settings)
            planned = plan(spec, llm=llm, settings=settings)
        fails = check_spec(spec, row["spec_expect"]) + check_plan(
            planned, spec, settings.budgets.max_planner_queries)
        passed += not fails
        print(f"{'PASS' if not fails else 'FAIL'} {row['id']} [{spec.draft.question_type}] "
              f"{[f.field_key for f in spec.draft.required_fields]}"
              f"{' listing=' + str(spec.draft.listing.count) if spec.draft.listing else ''}")
        for q in planned.queries:
            print(f"      q: {q.query}  -> {q.targets}")
        for fail in fails:
            print(f"      ✗ {fail}")
        if args.record:
            FIXTURES.mkdir(parents=True, exist_ok=True)
            (FIXTURES / f"{row['id']}.json").write_text(json.dumps({
                "question": row["question"], "as_of": row["as_of"],
                "spec": spec.draft.model_dump(mode="json"),
                "plan": planned.model_dump(mode="json"),
            }, indent=1, ensure_ascii=False) + "\n")
    print(f"\n{int(passed)}/{len(rows)} questions pass all checks. Trace: {sink_path}")
    return 0 if passed == len(rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
