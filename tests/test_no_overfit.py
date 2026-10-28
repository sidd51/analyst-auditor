"""Fail CI if eval-specific words leak into the pipeline (ADR-005).

v1 was tuned to nine questions: entity aliases, field names, regexes and
prompt examples all named eval entities. Pipeline code and prompts must
work for any question, so none of these may appear in them.

The blocklist covers the v1 eval entities, their answers, and v1's
hand-built field keys. Extend it from evals/datasets/questions.jsonl when
the 150-question set lands (P12). Matching is case-insensitive and whole-word,
except for prefixes marked with a trailing `*`.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCANNED = [ROOT / "analyst_auditor", ROOT / "prompts"]
SUFFIXES = {".py", ".md", ".json", ".txt", ".yaml", ".yml", ".toml", ".html", ".jinja"}

BLOCKLIST = [
    # v1 eval entities
    "titan", "tanishq", "infosys", "finacle", "rbi", "reserve bank", "tcs", "tata consultancy",
    "hcltech", "wipro", "mospi", "monetary policy committee", "mpc", "imf",
    "international monetary fund", "world bank",
    # v1 eval answers
    "ajoy", "chawla", "venkataraman", "salil", "parekh", "pravin rao", "bengaluru",
    "178650", "267000", "130144", "5.25",
    # v1 domain vocabulary and hand-built field keys
    "repo", "crore", "lakh", "jewell*", "gdp", "chosen_figure*", "md_name", "md_date",
    "repo_rate", "decision_date", "store_count", "ceo_title",
]


def _pattern(term: str) -> re.Pattern[str]:
    if term.endswith("*"):
        return re.compile(rf"\b{re.escape(term[:-1])}", re.IGNORECASE)
    return re.compile(rf"\b{re.escape(term)}\b", re.IGNORECASE)


PATTERNS = {term: _pattern(term) for term in BLOCKLIST}


def scanned_files() -> list[Path]:
    return sorted(p for root in SCANNED if root.exists() for p in root.rglob("*")
                  if p.is_file() and p.suffix in SUFFIXES)


def find_leaks(text: str) -> list[str]:
    return [term for term, pattern in PATTERNS.items() if pattern.search(text)]


def test_scans_the_package():
    assert any(p.name == "pipeline.py" or p.name == "config.py" for p in scanned_files())


@pytest.mark.parametrize("path", scanned_files(), ids=lambda p: str(p.relative_to(ROOT)))
def test_no_eval_words_in_pipeline(path):
    leaks = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        for term in find_leaks(line):
            leaks.append(f"line {number}: {term!r} in {line.strip()[:100]!r}")
    assert not leaks, "eval-specific words in pipeline code:\n" + "\n".join(leaks)


@pytest.mark.parametrize("text,leak", [
    ("alias = {'RBI': 'Reserve Bank'}", "rbi"),
    ("JEWELLERY brand rule", "jewell*"),
    ("field_key == 'repo_rate'", "repo_rate"),
])
def test_guard_catches_planted_leaks(text, leak):
    assert leak in find_leaks(text)


def test_guard_ignores_substrings_inside_other_words():
    assert find_leaks("repository report impfx mpcx") == []
