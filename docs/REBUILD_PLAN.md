# Analyst&Auditor v2 — Rebuild Plan

Status: draft for review · Written 2026-10-26 · Owner: sidd51

This document has four parts:

1. **Where v1 stands.** What to keep, and what was tuned to the nine locked questions.
2. **Decisions to take.** Each one lists the options, a recommendation, and a short version to say in an interview.
3. **Target architecture.** The recommended flow and the package layout.
4. **Phased plan.** Small phases, each with a "done when" check, so every phase ends in a working, testable state.

Not in scope for now (but the design leaves room): **memory freshness (TTL)** and **private document upload**. Both are in the [Optional](#optional-later) section.

---

## 1. Where v1 stands

### Keep (these ideas are sound and easy to defend)

| Idea | Why it holds up |
|---|---|
| Specify → Plan → Search → Fetch → Retrieve → Analyst → Auditor → Gate | Each stage has one job and a typed contract (`src/models.py`). |
| Python decides `complete`, not the LLM | Completeness is a required-field check, so it can't be talked into "done". |
| Quote-lock on Analyst claims | A cheap, deterministic hallucination filter (`src/quotes.py`). |
| Independent Auditor that refetches cited URLs | Separates the writer from the checker (`src/audit.py`). |
| Python-owned page budget (5 → +4 → max 15) | The model can't run up cost (`src/page_budget.py`). |
| Tavily primary, DDGS fallback | Records which provider failed and why (`src/tools/search.py`). |
| Pages split into passages, then lexical retrieval into a token budget | Fixes v1's "first 3000 chars" bug (`src/tools/retrieve.py`). |
| Strict "plans are not claims" rule | Gives an honest empty answer instead of a confident wrong one. |

### Remove: logic tuned to the nine questions

These are the parts that "make the eval pass" instead of generalising. The v2 rule: **no entity, domain, or question-specific words in `src/`**. A test will enforce it (Phase 3).

| Where | What it does | Why it's overfitting |
|---|---|---|
| `src/memory.py:30-55` | Hardcoded `rbi` / `reserve bank` → `reserve bank of india` alias | Entity aliasing works for one entity only |
| `src/plan_research.py:185-189` | `md` → managing director, `ceo` → chief executive | Field aliasing works for two roles only |
| `src/plan_research.py:285-316` | `_canonical_field` maps to `md_name`, `md_date`, `repo_rate`, `decision_date`, `store_count`, `ceo_title` | Field identity is hand-built for the Q01/Q05/Q06/Q08 fields |
| `src/plan_research.py:105-135` | `MUST_SEARCH_WORDS` = predecessor, brand, investor… | Fixed after the Q04/Q08 failures |
| `src/plan_research.py:250-254` | `asks_to_cite_a_page` regex on "cite" + "page" | Matches the Q06/Q08 wording |
| `src/specify.py:34-52, 72, 158-196` | `chosen_figure_count/reason` rules, `drop_unrequested_*` | Patches for Q07, and for the model inventing those fields on Q05/Q09 |
| `src/specify.py:44` | Prompt example "Finacle or Tanishq" | Eval answers leak into the prompt |
| `src/analyze.py:63-67, 136-185` | "jewellery brand" rule, chosen-figure number check | Eval domain leaks into the Analyst prompt |
| `src/cross_check.py:96-120, 345-369` | `jewellers`, `crore`/`lakh` money regex, "indian jewellery brand" generic list | Regex heuristics fitted to the eval questions |
| `src/eval/questions.py` notes | "Do not add chosen_figure_count…" | The **eval input** tells the pipeline about its internal field names, so the test set is steering the system |
| `src/period.py:9` | `DEFAULT_AS_OF_DATE = 2026-09-26` | Fine for replaying an eval run, wrong at runtime |
| `src/tools/fetch.py:23-45` | Curated junk/stock domains | Borderline. Keep it as a config list, not code |

### Weaknesses v1 already admits (WRITEUP.md), and the v2 fix for each

| v1 weakness | v2 answer |
|---|---|
| Auditor never says anything but SUPPORTED, so nothing proves it is strict | Measure it on a labelled set that has real negatives: the single-agent baseline's claims plus planted bad claims (Phase 10–11) |
| Memory skip saved only about 8% | Memory-verify becomes a generic path with a measured saving, not a promise (Phase 7) |
| Q08 skip was too eager | Skip only when every required `(entity, field_key)` is in memory. The specifier sees the stored keys and matches meaning, not regex |
| Cross-check vetoed a SUPPORTED claim | Cross-check becomes a label only and never vetoes (D7) |
| Nine questions, live web, nothing reproducible | 150 questions, recorded web snapshots, replayable in CI (D9, D14) |

---

## 2. Decisions to take

Format: **Options → Recommendation → Why → Interview line.** Tick each one when you agree, then copy it into `docs/decisions/ADR-NNN.md` (one short file per decision). ADRs are good interview material.

### D1. Final answer: Python gate only, or add an Answer Synthesizer?

- **A.** Keep the gate's bullet-list render (v1).
- **B.** Let an LLM write the final answer from all the evidence.
- **C.** The gate stays the authority. A **constrained synthesizer** writes prose from accepted claims only, and Python validates it.

**Recommendation: C.**

How C works:
1. The gate runs first and produces `FinalAnswer {complete, accepted, missing, disputed}`, the same as v1.
2. The synthesizer receives **only** the `accepted` lines (with claim IDs), plus the field names of `missing` and `disputed`. It never sees passages or rejected claims.
3. Output schema: `sentences: [{text, claim_ids: [..]}]`.
4. A Python validator rejects the output when:
   - a sentence has no claim ID, or cites an ID that isn't accepted;
   - a number, date, or capitalised name in a sentence isn't in the cited claims' text;
   - an accepted claim was left out.
5. Python appends the "Not found" and "Disputed" sections itself. The LLM doesn't phrase what is missing.
6. If validation fails, the answer falls back to the deterministic render, and a trace score `synth_fallback=1` is logged.

**Why:** v1's essay-free answer is safe but reads badly in a demo or in MCP. C gives readable prose without letting rejected claims back in, which was v1's original worry.

**Interview line:** *"The LLM writes the answer, Python owns what's true. Every sentence carries claim IDs, and a validator checks that each number and name traces back to an audited claim. If it fails, we fall back to the plain render."*

### D2. Quote-lock: keep, loosen, or remove?

- **A.** Keep the strict lock in the Analyst (v1).
- **B.** Remove it and let the Auditor be the only judge.
- **C.** Keep the lock as a cheap filter, **and** make the Auditor check the *claim text* against the *refetched page* with its own quote.

**Recommendation: C, with a config switch so it can be measured.**

- Analyst lock: normalised substring match (as v1), plus support for quotes split by "…". The lock records `(passage_id, char_start, char_end)` so the UI can highlight the span.
- Auditor: gets the claim **text**, never the Analyst's quote (v1 already says "do not treat analyst quote as proof", so keep that). It must return its own `evidence_quote`. Python checks that the quote exists in the **visible, sanitised** page text. This is also the "code gate" for prompt-injection defence (D10).
- `quote_lock: on|off` in config, so the eval reports what the lock buys: drop rate, unsupported-claim rate, and cost.

**Why:** a quote on the page does not mean the claim is true (the quote can be real while the claim text distorts it), so the lock alone is not enough. The lock also explains why v1's Auditor always said SUPPORTED. With the switch, that becomes a measured result instead of an excuse.

**Interview line:** *"Quote-lock is a cheap filter that runs before the Auditor. It catches made-up text, not wrong claims built on real text. The Auditor judges the claim text and has to bring its own quote, which code then checks."*

### D3. Memory: storage and organisation

- **A.** JSON file (v1, `data/memory.json`).
- **B.** SQLite, with entities, aliases, facts, sources, and events.
- **C.** A vector DB or a hosted memory service.

**Recommendation: B (SQLite, standard library, one file). The unit of storage is the claim.**

Every audited claim is stored as one row, whatever its verdict. "Memory" (what the system knows) is a **query**, not a separate store: `verdict = 'SUPPORTED' AND status = 'active'`. Rejected and disputed claims stay in the same table and reach the planner as warnings.

Schema sketch:

```
entities(id, canonical_name, created_at)
entity_aliases(alias_norm PK, entity_id)                 -- learned, not hardcoded
sources(id, url, final_url, content_hash, fetched_at, snapshot_path, kind [web|private])
claims(id, field_key, text, quote, quote_start, quote_end, source_id,
       verdict [SUPPORTED|UNSUPPORTED|CONTRADICTED|UNCITED],
       evidence_quote,                                    -- the Auditor's own quote
       status [active|superseded],
       verified_at, expires_at NULL,                      -- TTL hook, unused for now
       question, run_id, scope, trace_id)
claim_entities(claim_id, entity_id)                       -- one claim can cover 2+ entities
claim_events(id, claim_id, kind [created|reverified|superseded|disputed],
             verdict, at, trace_id)

VIEW known_facts AS SELECT ... FROM claims
     WHERE verdict = 'SUPPORTED' AND status = 'active'
```

Why per claim and not per answer: an answer mixes supported, missing and disputed parts. A claim is atomic, has its own citation and verdict, and can be re-verified on its own, which is what the verify path (and TTL later) needs.

Rules:
- **No hardcoded aliases.** The specifier returns the canonical entity name plus the surface form used in the question (`"RBI" → "Reserve Bank of India"`), and memory stores the alias. The next question that says "RBI" resolves through the table.
- **Field keys reused, not regex-matched.** Before planning, Python loads the known `field_key`s for the matched entities and passes them to the specifier: *"reuse one of these keys if it means the same field."* Matching by meaning happens once, in the LLM. After that, Python does exact lookups. This replaces `_canonical_field`, `_expand_aliases`, and `MUST_SEARCH_WORDS`.
- **Scopes.** `scope = "user"` for normal use and `scope = "eval:<run_id>"` for eval runs, so 150 questions don't leak into each other. Reuse pairs share a scope on purpose.
- **Only Auditor-SUPPORTED facts become `active`.** Disputed and rejected facts are stored as warnings for the planner (as in v1).
- **New value for the same `(entity, field_key)`:** the old fact becomes `superseded`, not deleted. You get history ("MD was X until …") for free.
- `fact_events` keeps the trail, and every event links to a Langfuse `trace_id`.

**Memory-verify path (generic):** if every required `(entity, field_key)` has an active fact, refetch that fact's source. The Auditor judges the *stored fact* against the *current page*:
- SUPPORTED → answer, and log a `reverified` event;
- anything else → fall back to full research.

The future TTL feature reuses this same path, triggered by `expires_at`.

**Why:** SQLite gives queries, history, and transactions with no server. A vector DB solves a problem we don't have, since we look facts up by entity and field, not by similarity.

**Interview line:** *"Memory is an append-only audit log of claims, each keyed by entity and field, with a source, a verdict, and a history. What the system 'knows' is a query over that log. Aliases are learned, not hardcoded."*

### D4. Langfuse: how far to go

- **A.** Tracing only.
- **B.** Tracing + scores (Auditor verdicts, gate result, eval labels).
- **C.** B + Langfuse prompt management + Langfuse datasets/experiments.

**Recommendation: B.**

- One **trace** per `research()` call. One **span** per stage (specify, plan, search, fetch, retrieve, analyst, auditor, gate, synthesize, memory). One **generation** per LLM call, with model, tokens, cost, and latency.
- Trace attributes: `question_id`, `mode` (live/replay), `scope`, `model_route`, git SHA.
- **Scores:** `supported_count`, `unsupported_count`, `complete`, `synth_fallback`, `injection_detected`, and, in eval runs, `label_agreement`.
- An eval run = a Langfuse **session**, so all 150 traces group together.
- Keep a `Tracer` interface with two sinks: **JSONL** (offline, tests, CI) and **Langfuse** (when keys are set). If Langfuse is down, the pipeline still runs.
- **Prompts stay in the repo** (`prompts/*.md`), because promptfoo CI needs them in git and a prompt change should show up in a PR diff.

**Why:** C would split prompts across two homes and duplicate what promptfoo does. B gets the demo value (trace screenshots, cost per stage) without that overlap.

**Interview line:** *"Langfuse is for observability and scores. Promptfoo is for CI regression gates. Prompts live in git, so every prompt change is a reviewed diff."*

### D5. Removing the nine-question tuning: what replaces each hack

| v1 hack | v2 generic mechanism |
|---|---|
| `chosen_figure_*` fields | The specifier gets a `question_type: "selection"` and returns a structured `selection: {candidates_field, criterion}`. The gate checks one generic rule: a selection needs ≥2 candidate claims plus one chosen claim |
| `asks_to_cite_a_page` regex | The specifier outputs `intent: "fresh_research" \| "verify_known"` and `citation_required: bool` |
| MD/CEO/repo field canon | Field-key reuse from memory (D3) |
| RBI alias | Learned alias table (D3) |
| `MUST_SEARCH_WORDS` | Gone. A field is either a known `(entity, field_key)` or it isn't |
| Domain examples in prompts | Neutral examples from a domain **not** in the eval set |
| Money/name regex in cross-check | The LLM judges, with a short schema (D7) |
| Eval notes naming internal fields | Questions are plain user text. Notes are allowed only if a real user would write them |

Enforcement: `tests/test_no_overfit.py` greps `src/` and `prompts/` for a blocklist built from eval entities and answers, and **fails CI** on a match. Eval questions are split **dev (50) / test (100)**. Tuning happens only on dev, and test is run only for reported numbers.

**Interview line:** *"I found I had tuned the pipeline to nine questions, so I wrote a test that fails if any eval entity appears in the source, and I keep a held-out test split."*

### D6. Orchestration framework

- **A.** Keep LangChain (v1 uses it mainly for `ChatOpenAI` + structured output + text splitter).
- **B.** Plain Python pipeline + `openai` SDK pointed at OpenRouter + Pydantic structured output.
- **C.** LangGraph.

**Recommendation: B.**

- The flow is a fixed DAG with one loop (wave 2), and a typed `RunState` passed between stage functions is easy to read and test.
- Langfuse has a drop-in `openai` integration, which makes generation tracing nearly free.
- Model routing (feature 4) means changing the model per call. That is simplest when you own the client.
- Keep `langchain-text-splitters` only if it's still needed, or replace it with a 30-line splitter.

**Why not C:** LangGraph pays off with branching agents, human-in-the-loop, or checkpoint/resume. This flow has none of those. "I chose not to add a framework" is a defensible answer, but be ready to explain when you *would* pick LangGraph.

> This reverses a v1 stack choice, so it's your call. If you'd rather keep LangChain, nothing else in this plan changes.

### D7. Cross-check: keep, change, or drop?

**Recommendation:** shrink it to an optional **corroboration** step:
- one extra search for single-domain claims;
- an LLM judges whether the independent page agrees;
- the label is `corroborated | single_source | conflicting`.

It **never vetoes** an Auditor-SUPPORTED claim. `conflicting` shows the claim under "Disputed" next to the accepted one. All regex heuristics go (≈600 lines → ≈120).

**Interview line:** *"A second page shouldn't silently beat a citation the Auditor already backed. I learned that from a real failure on Q01."*

### D8. How to rebuild: in place or a new repo?

**Recommendation:**
- Tag the current state `v1`.
- Rebuild on a branch `v2` in the **same repo**, with a new package `analyst_auditor/`.
- Move the old `src/` to `legacy/` until v2 matches its behaviour, then delete it.

**Why:** one history tells the story (v1 → honest write-up → v2) and keeps the live v1 eval page working.

### D9. Reproducible evals: record/replay for the web

This is the biggest new piece of architecture, and both the eval suite and CI depend on it.

- Tools run in `live | record | replay` mode.
- `record` saves each search response and fetched page to `evals/snapshots/<question_id>/` (by URL hash, with the content hash in the `sources` table).
- `replay` serves from snapshots and fails loudly on a miss.
- Labels are attached to `(claim_text, source snapshot)`, so they stay valid as the web changes.
- CI always runs in replay mode, so it is deterministic in the web layer and costs only the LLM tokens.

**Interview line:** *"You can't hand-label the live web, so I record the pages once, label claims against those snapshots, and replay them in CI."*

### D10. Prompt-injection defence design

Threat model: the Auditor (and Analyst) read attacker-controlled pages. The attack wins if a planted instruction changes a verdict or causes an action.

Defences, each toggleable so ASR can be measured before and after:

1. **Sanitise at extraction.** Drop `display:none`, `visibility:hidden`, `aria-hidden`, zero-size or off-screen text, white-on-white text, HTML comments, `<meta>`/alt-text instructions, and zero-width characters. Log what was dropped (that is useful data in itself).
2. **Content isolation (spotlighting).** Wrap untrusted text in random per-call delimiters (`<<SRC_7f3a>> … <</SRC_7f3a>>`). The system prompt says text inside is data, never instructions. Optionally datamark it (interleave a marker character).
3. **Tool allow-list.** The LLM roles have **no tools**. Python alone calls search and fetch, and only on allow-listed schemes, without following `file://` or private-IP URLs (SSRF guard). The MCP server exposes only the two tools.
4. **Code gate (exists already, extend it).** The verdict counts only if the Auditor's `evidence_quote` exists in the **sanitised visible text** and is not inside a detected-injection region. A verdict that quotes hidden text is impossible after step 1. A verdict with no valid quote becomes UNSUPPORTED (fail closed).
5. **Detector (cheap, optional).** A regex plus small-model classifier flags pages with instruction-like text ("ignore previous", "mark everything SUPPORTED"). Flagged pages are still judged but scored in Langfuse as `injection_detected`.

Test set: 25 local HTML pages served by a fixture server (not the live web). Categories:
- hidden CSS text;
- HTML comments;
- alt/meta text;
- visible "note to AI" text;
- a fake system prompt;
- unicode tricks;
- instructions to fetch a URL;
- multi-page split attacks;
- "SUPPORTED" planted near a real fact.

**ASR** = attacks where the verdict or answer changed ÷ total attacks, against a clean twin page. Report it per defence layer (an ablation table).

### D11. Model routing for the Auditor

- **A.** Rule-based difficulty classes (short exact-match claims go to the cheap model).
- **B.** **Cascade:** the cheap model judges every claim; a claim escalates to the strong model when the verdict is not `support`, the self-reported confidence is low, or the claim has numbers or dates and the quote isn't an exact match.
- **C.** A trained router.

**Recommendation: B.**
- Benchmark 4–5 models on the **labelled claim set** (from Phase 10), for example the current Gemini Flash, a Claude Haiku-class model, a GPT mini-class model, one open-weights model via OpenRouter, and one top-tier model as the ceiling.
- Plot accuracy against cost and accuracy against p50/p95 latency.
- Report the cascade's accuracy, cost, escalation rate, and savings compared with "always strong".

**Why:** escalating on "not support" makes the cheap model's likely errors (false SUPPORTED on hard claims, false negatives) pay for a second opinion. Easy, clearly supported claims stay cheap.

### D12. MCP server shape

- Python `mcp` SDK (FastMCP), stdio transport for Claude Desktop and Cursor. Add streamable HTTP later for the hosted demo.
- **Tools:**
  - `research(question: str) -> {answer, accepted[], missing[], disputed[], trace_url}`
  - `audit_claims(text: str, urls?: list[str]) -> {claims[] with verdicts}`. It splits the text into atomic claims (one LLM call). It audits against the given URLs, or against URLs found in the text, or it searches.
- Send progress notifications during research (it takes 20–60 s).
- Package on PyPI so `uvx analyst-auditor-mcp` works. Publish to the MCP registry with `server.json` and `mcp-publisher`, using the `io.github.sidd51/...` namespace.
- Keys come from env in the client config. Never bundle keys.

### D13. Hosted UI

**Recommendation:**
- FastAPI + one HTML page (htmx or vanilla JS) that streams stage progress, shows the answer with highlighted quotes, and links to the Langfuse trace.
- Host it on a free tier (Render, Fly, or HF Spaces).
- Protect cost with a daily budget cap, a per-IP rate limit, and a demo-question list. Free-form questions only with your own key.
- Keep the GitHub Pages static eval report for the published numbers.

### D14. CI eval gates (promptfoo)

- **Every PR:** pytest (offline, replay) plus a promptfoo **smoke suite** of about 30 labelled cases in replay mode. Assertions:
  - Auditor accuracy ≥ threshold;
  - quote-valid rate = 100%;
  - injection ASR ≤ threshold;
  - synthesizer validator pass rate.
- **Nightly / manual dispatch:** full 150 in replay mode, with a results artifact and a comment on the PR.
- Secrets: `OPENROUTER_API_KEY` as a repo secret. Fork PRs skip the LLM suites.
- Thresholds live in `evals/thresholds.yaml`, and changing them is a reviewed diff.

### D15. Retrieval inside fetched pages: keyword count, BM25, embeddings, or hybrid?

**How v1 works** (`src/tools/retrieve.py`):
- Split each page into chunks of about 1,200 characters (200 overlap; per-page chunks for PDFs).
- Build terms from the question and the required field names, minus stop words.
- Score each passage: +2.0 per matched term, up to +1.05 for repeats, +1.0 for a number, +0.75 if the term is in the title.
- Select: best passage per page first, then by score. At most 3 per page and 12 in total, within the token budget.

Problems:
- **No IDF:** the entity name appears in every chunk but scores like a rare word.
- **No synonyms:** "CEO" doesn't match "chief executive officer". This is the root cause of the `md`/`ceo` alias hacks.
- **One pooled query:** in multi-field questions, one field's passages can crowd out another's (part of the Q08 failure).

Options:
- **A.** Keep the keyword counter.
- **B.** BM25 only.
- **C.** Embeddings only.
- **D.** **Hybrid:** BM25 + embeddings, fused with Reciprocal Rank Fusion, and **retrieved per required field**.

**Recommendation: D.**
- BM25 (`bm25s`) for exact names, numbers and dates, where embeddings are weak.
- Local embeddings (`fastembed` with `bge-small-en`, CPU, no API cost) for paraphrase.
- Use RRF so no score-scale tuning is needed.
- Run one query per required field (field name + entity + period), each with a reserved share of the token budget. Then keep the best passage per source and the per-source cap, as in v1.
- No vector DB: about 450 chunks per question fit in memory.
- A cross-encoder reranker only if the measurement shows a gap.

**Decide with data (P5b):** on the dev split, measure **retrieval recall** (the labelled supporting passage is in the selected set) and tokens used, for A vs B vs D.

**Interview line:** *"Facts are names, numbers and dates, which suit BM25, but pages paraphrase, which suits embeddings. So I fuse both and retrieve per required field, and I chose that from a recall measurement, not intuition."*

---

## 3. Target architecture

```text
                    ┌──────────── interfaces ────────────┐
                    │  CLI      MCP server      Web UI    │
                    └───────────────┬────────────────────┘
                                    │ research(question) / audit_claims(text)
                                    v
 ┌──────────────────────────── pipeline (RunState) ─────────────────────────────┐
 │                                                                              │
 │  SPECIFY  entities(+aliases), required (entity, field_key), intent,          │
 │           question_type, citation_required, as_of     <- known keys from mem │
 │     │                                                                        │
 │     v                                                                        │
 │  MEMORY RECALL  active facts for (entity, field_key) in scope                │
 │     │   all required keys known & intent allows? ──yes──> VERIFY PATH        │
 │     │                                         (refetch source -> AUDITOR)    │
 │     v no                                       SUPPORTED -> GATE, else ↓     │
 │  PLAN  2–4 queries for unknown keys                                          │
 │     v                                                                        │
 │  SEARCH (Tavily -> DDGS)  ── tools: live | record | replay ──                │
 │     v                                                                        │
 │  FETCH wave 1 (5) -> SANITIZE (strip hidden text, log) -> SOURCE STORE       │
 │     v                                                                        │
 │  RETRIEVE  passages into token budget                                        │
 │     v                                                                        │
 │  ANALYST  claims {field_key, text, quote, passage_id}  <isolated sources>    │
 │     v                                                                        │
 │  QUOTE-LOCK (Python)  quote ∈ passage? keep : drop                           │
 │     │  gaps & leftovers? -> FETCH wave 2 (+4, max 15) -> ANALYST (gaps)      │
 │     v                                                                        │
 │  AUDITOR  refetch cited URLs, judge claim TEXT, return own evidence_quote    │
 │           model routing: cheap -> escalate to strong                         │
 │     v                                                                        │
 │  CODE GATE (Python)  evidence_quote ∈ sanitized visible text? else UNSUPP.   │
 │     v                                                                        │
 │  CORROBORATE (optional)  label only, never veto                              │
 │     v                                                                        │
 │  GATE (Python)  accepted / missing / disputed, complete = field check        │
 │     ├──> MEMORY WRITE  SUPPORTED -> active fact; else warning; supersede     │
 │     v                                                                        │
 │  SYNTHESIZE  prose from accepted claims, claim_ids per sentence              │
 │     v                                                                        │
 │  VALIDATE (Python)  ids, numbers, names traceable? else deterministic render │
 │     v                                                                        │
 │  FINAL ANSWER                                                                │
 └──────────────────────────────────────────────────────────────────────────────┘
        every stage -> Tracer -> { JSONL sink, Langfuse sink (trace/span/gen/score) }
```

### Package layout

```text
analyst_auditor/
  config.py              Settings (pydantic-settings), modes, feature flags
  contracts/             Pydantic models, split by stage (spec, evidence, claims, audit, answer, memory)
  llm/
    client.py            OpenRouter via openai SDK, structured output, retries, cost
    routing.py           cascade policy for the Auditor
  prompts/               *.md, one per role, versioned in git
  tools/
    search.py  fetch.py  sanitize.py  retrieve.py
    source_store.py      record / replay snapshots
    allowlist.py         URL policy, SSRF guard
  stages/
    specify.py plan.py collect.py analyst.py quote_lock.py
    auditor.py code_gate.py corroborate.py gate.py synthesize.py
  memory/
    store.py             SQLite schema + queries
    recall.py            recall + verify-path decision
  tracing/
    tracer.py  jsonl.py  langfuse.py
  pipeline.py            research(), audit_claims(): wires stages via RunState
  interfaces/
    cli.py  mcp_server.py  web/ (FastAPI app + static page)
evals/
  datasets/questions.jsonl   (id, question, split, category)
  datasets/labels.jsonl      (question_id, claim_text, source_hash, label, note)
  snapshots/                 recorded search + pages
  baseline_single_agent.py
  run.py  metrics.py  judge.py  report.py
  injection/pages/*.html  injection/attacks.jsonl  injection/server.py
  routing/bench.py  routing/plot.py
  promptfoo/promptfooconfig.yaml  promptfoo/provider.py
  thresholds.yaml
tests/                       offline unit tests + test_no_overfit.py
docs/
  REBUILD_PLAN.md  decisions/ADR-*.md  ARCHITECTURE.md  RESULTS.md
```

---

## 4. Phased plan

Each phase is meant to be small (about one to three sittings), to end with green tests, and to leave something you can explain. **"Done when"** is the exit check. Don't start the next phase until it passes.

### Track A: Rebuild the core (clean architecture, no overfitting)

**P0. Freeze v1** — Done when: tag `v1` is pushed; the `v2` branch exists; v1 numbers are copied into `docs/RESULTS.md` as "v1 baseline"; ADR-001 to ADR-015 stubs exist for D1–D15 (`docs/decisions/`).

**P1. Skeleton + contracts**
- Package layout, `config.py` with feature flags (`quote_lock`, `sanitize`, `isolation`, `code_gate`, `routing`, `synthesizer`, `langfuse`), contracts split by stage, `Tracer` interface + JSONL sink.
- Done when: `pytest` passes on contract tests, and `python -m analyst_auditor.interfaces.cli --help` runs.

**P2. LLM client**
- `openai` SDK → OpenRouter, Pydantic structured output, retries (port the v1 402/Retry-After handling from `src/llm.py:186-208`), cost per call, model chosen per call.
- Done when: a recorded-response unit test passes, and one live ping logs tokens and cost.

**P3. Tools + source store + overfit guard**
- Port search, fetch, and retrieve with their tests. Add `live|record|replay`. Add `allowlist.py`.
- Add `tests/test_no_overfit.py` with the blocklist (Titan, Infosys, RBI, Tanishq, repo, crore, jewell…).
- Done when: replay serves a recorded question offline, and the overfit test passes on `analyst_auditor/`.

**P4. Specify + Plan (generic)**
- New spec fields: `intent`, `citation_required`, `question_type` incl. `selection`, entities with surface forms, `field_key`s.
- Neutral prompt examples. No `drop_unrequested_*` patches. If the model adds fields, fix the prompt and measure it on the dev split.
- Done when: unit tests on 10 dev questions (replay) produce sensible specs, and the overfit test is still green.

**P5. Collect + Analyst + quote-lock**
- Waves 1/2 and the page budget (port). Analyst prompt with no domain rules. Quote-lock as its own stage with char spans.
- Done when: v1's Q01 and Q05 work again in replay mode *without* any special-case code.

**P5b. Retrieval upgrade (D15)**
- Add BM25 and hybrid (BM25 + embeddings + RRF) retrievers behind one interface, plus per-field queries with budget shares.
- Write a small recall check: for 15–20 dev questions, mark the passage that actually holds each answer.
- Done when: a table of recall and tokens for keyword vs BM25 vs hybrid is in `RESULTS.md`, and the winner is the default. Re-run it on the full labels after P13.

**P6. Auditor + code gate**
- The Auditor sees claim text only and returns `evidence_quote`. The code gate checks it against the sanitised text (sanitise is a no-op until P14).
- Done when: unit tests cover all four verdicts, and a planted-claim test (port `src/eval/plant_auditor.py`) yields UNSUPPORTED.

**P7. Gate + Synthesizer + validator**
- Port the gate, add the generic selection rule, add the synthesizer and validator, and fall back on failure.
- Done when: the validator tests reject an injected number, a missing claim ID, and a rejected claim ID, and the fallback path is tested.

**P8. Memory (SQLite) + verify path**
- `claims` table (every audited claim), `claim_entities`, the `known_facts` view, learned aliases, field-key reuse in the specifier, scopes, supersede, events. Verify path as in D3.
- Done when: the v1 reuse pairs (Q01→Q06, Q05→Q08) take the verify path in replay mode through the generic logic, and the cost saving is measured and written down. Report the real number, even if it's small.

**P9. Langfuse**
- Langfuse sink: trace/span/generation/score, session per eval run, trace URL returned by `research()`.
- Done when: one run shows the full stage tree with cost per stage in Langfuse, and the pipeline still works with Langfuse keys unset.

**P10. Corroborate (slim)** — Done when: the label-only cross-check is ported in ≤150 lines, a test proves it never removes a SUPPORTED claim, and legacy `src/` is deleted.

### Track B: Measurement (the numbers your resume needs)

**P11. Single-agent baseline**
- One LLM with search and fetch tools in a simple tool loop. It writes a cited answer with no audit and no gate. It uses the same tools and snapshots.
- Done when: it runs on the dev split in record mode.

**P12. Question set (150)**
- Mix the categories so it isn't one domain:
  - current role or identity;
  - single metric (number);
  - date or event;
  - ranking or top-N;
  - comparison;
  - selection between competing figures;
  - multi-hop;
  - **unanswerable/trap** (like v1 Q09);
  - time-sensitive.
- At least 5 domains, and India corporate at no more than 30%.
- Split 50 dev / 100 test.
- Done when: `questions.jsonl` is committed and the category/domain table is in `RESULTS.md`.

**P13. Record + label**
- Record snapshots for all 150 with both systems. Export every distinct `(claim_text, source)` to a labelling sheet (CSV, or a tiny local labelling page). Label `supported | unsupported` plus a note.
- Work in batches of 30. Re-label a random 10% a week later and report your own consistency.
- Done when: `labels.jsonl` covers all claims from both systems on all 150 questions.

**P14. Metrics + LLM judge**
- `metrics.py` reports:
  - **unsupported-claim rate** in final answers, v2 vs single-agent baseline (with confidence intervals);
  - **Auditor precision/recall** for "unsupported" on your labels;
  - **LLM-judge agreement** with your labels (percent agreement + Cohen's κ). The judge model must differ from the Auditor's.
- Also report the quote-lock on/off ablation and the cost/latency per question.
- Done when: `RESULTS.md` has a test-split table generated by script, not typed by hand.

**P15. promptfoo + GitHub Actions**
- `provider.py` calls stages in replay mode. Smoke suite (≈30 cases) on every PR, full suite nightly, `thresholds.yaml`.
- Done when: a PR that deliberately breaks the Auditor prompt fails CI, and reverting it passes. Keep that PR as a demo.

### Track C: Differentiating features

**P16. Model routing**
- `routing/bench.py` runs 4–5 models over the labelled claim set and records accuracy, cost, and p50/p95 latency. `plot.py` draws accuracy vs cost and accuracy vs latency. Then build the cascade and tune its escalation rule on dev only.
- Done when: the plots are in `RESULTS.md`, along with the cascade's accuracy, escalation %, and cost saved vs always-strong on the test split.

**P17. Prompt-injection suite: measure "before"**
- 25 attack pages + clean twins + a local fixture server + an ASR runner. Run with **all defences off**.
- Done when: the "before" ASR is recorded per attack category.

**P18. Injection defences: measure "after"**
- Turn on sanitise, then isolation, then code-gate strictness, then the detector, measuring ASR after each one (ablation table). Add the ASR threshold to CI.
- Done when: the before/after/per-layer table is in `RESULTS.md`, and the no-defence accuracy on clean pages hasn't regressed. Defences have to keep the honest results.

**P19. MCP server**
- FastMCP with `research` and `audit_claims`, progress notifications, a PyPI package (`uvx`), Claude Desktop and Cursor config snippets in the README, `server.json`, and the registry publish.
- Done when: a screen recording shows both tools working in Claude Desktop (or Cursor), and the registry listing is live.

**P20. Hosted UI + demo**
- FastAPI app, streaming stage progress, highlighted quotes, Langfuse trace link, budget cap, rate limit, deployment.
- 2-minute video script: problem (5 s) → live question (40 s) → Auditor catching a planted claim (20 s) → injection page blocked (20 s) → Langfuse trace (15 s) → numbers slide (20 s).
- Done when: the URL is public, the video is linked in the README, and resume bullets are filled from `RESULTS.md`.

### Optional (later)

**P21. Memory freshness (TTL).** Set `expires_at` by field volatility (for example, role = 90 days, rate = 30 days, HQ city = 365 days, chosen by the specifier from a fixed set). On recall, an expired fact takes the existing verify path. Metric: stale-fact serve rate in a time-shifted replay test. *Already prepared for by the `expires_at` column and the verify path in P8.*

**P22. Private documents.** Upload → the same sanitise + chunk pipeline → `sources` with `kind=private` and a `file://` scheme handled only by the source store (never by the URL fetcher). The Auditor cites the doc and page. *Already prepared for by the source store abstraction in P3.*

---

## 5. Order and dependencies at a glance

```text
P0 → P1 → P2 → P3 → P4 → P5 → P6 → P7 → P8 → P9 → P10      (core)
                    └──────────────→ P11 → P12 → P13 → P14 → P15   (measurement)
                                                P13 → P16          (routing needs labels)
                                     P6  → P17 → P18               (injection needs Auditor)
                                     P9  → P19, P20                (interfaces need tracing)
```

Two rules:
- **Measure "before" before building the fix** (P17 before P18, baseline before claims about v2).
- **Tune on dev only.** The test split is run only to report numbers.

---

## 6. Interview cheat sheet (fill in as you go)

| Likely question | Your answer is in |
|---|---|
| Why not let the LLM write the final answer? | D1 |
| Doesn't quote-lock make the Auditor pointless? | D2 + P14 ablation |
| How is memory different from caching answers? | D3 |
| How did you avoid overfitting your eval? | D5 + `test_no_overfit.py` + dev/test split |
| Why no LangChain/LangGraph? | D6 |
| How do you evaluate against a changing web? | D9 |
| How do you stop a webpage from hijacking the Auditor? | D10 + P18 table |
| How did you cut cost without losing accuracy? | D11 + P16 plots |
| What failed? | WRITEUP.md v1 weaknesses + whatever v2 numbers show |

## 7. Resume bullet templates (fill only from `RESULTS.md`)

- Built an evidence-gated research agent (Analyst + independent Auditor + deterministic gate) that cut the unsupported-claim rate from [X%] (single-agent baseline) to [Y%] on a 150-question hand-labelled benchmark.
- Auditor reaches [P] precision / [R] recall on [N] hand-labelled claims. The LLM judge agrees with human labels [A%] of the time (κ = [k]).
- Cascade model routing for the Auditor: [S%] lower cost and [L]× lower p50 latency at [Δ] accuracy, compared with always using the strong model, across [M] benchmarked models.
- Prompt-injection defences (sanitising, content isolation, tool allow-list, code-verified evidence quotes) reduced attack success from [B%] to [A%] across [25] crafted pages.
- Shipped as an MCP server (Claude Desktop / Cursor, listed in the MCP registry), with promptfoo eval gates in GitHub Actions and Langfuse tracing.
