"""Command line entry point. `research` is added in P5, once the pipeline exists."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from typing import Literal

from pydantic import Field

from analyst_auditor.config import load_settings
from analyst_auditor.contracts.common import LLMOutput
from analyst_auditor.tracing import JsonlSink, Tracer


class Pong(LLMOutput):
    reply: Literal["pong"]
    note: str = Field(max_length=120, description="One short sentence.")


def _show_config(_: argparse.Namespace) -> int:
    settings = load_settings()
    # SecretStr fields serialise as "**********", so this is safe to print.
    print(json.dumps(settings.model_dump(mode="json"), indent=2))
    print(f"langfuse_enabled: {settings.langfuse_enabled}", file=sys.stderr)
    return 0


def _ping(args: argparse.Namespace) -> int:
    """One live structured call, traced, to prove keys, schema and cost work."""
    from analyst_auditor.llm import LLMClient

    settings = load_settings()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = settings.trace_dir / f"ping-{stamp}.jsonl"
    tracer = Tracer([JsonlSink(path)])
    with tracer.trace("ping"):
        result = LLMClient(settings, tracer).structured(
            name="ping",
            system="You are a connectivity check. Reply with the JSON schema only.",
            user="Reply pong, and say in one short sentence that structured output works.",
            schema=Pong,
            model=args.model,
            max_tokens=200,
        )
    u = result.usage
    print(f"{result.model}: {result.value.reply!r} - {result.value.note}")
    print(f"tokens in/out: {u.input_tokens}/{u.output_tokens}  cost: ${u.cost_usd:.6f} ({u.cost_source})"
          f"  latency: {result.latency_ms:.0f} ms  attempts: {result.attempts}")
    print(f"trace: {path}")
    return 0


def _collect(args: argparse.Namespace) -> int:
    """Search -> fetch -> retrieve with hand-written queries. Records or replays
    one question's web until the planner (P4) and collect stage (P5) exist."""
    import hashlib

    from analyst_auditor.tools import build_tools

    overrides = {"tool_mode": args.mode} if args.mode else {}
    settings = load_settings(**overrides)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = settings.trace_dir / f"collect-{args.question_id}-{stamp}.jsonl"
    tracer = Tracer([JsonlSink(path)])
    budgets = settings.budgets

    with tracer.trace("collect", question_id=args.question_id, mode=settings.tool_mode):
        tools = build_tools(settings, tracer, question_id=args.question_id)
        with tracer.span("search"):
            responses = [tools.search.search(q, max_results=budgets.search_results_per_query)
                         for q in args.query]
        urls = list(dict.fromkeys(hit.url for r in responses for hit in r.hits))
        with tracer.span("fetch"):
            if tools.mode == "record":
                tools.fetcher.prefetch(urls)
            fetched = tools.fetcher.fetch_many(urls, limit=budgets.initial_pages)
        with tracer.span("retrieve"):
            retrieval = tools.retriever.retrieve(
                fetched.sources, question=args.question, requirements=[],
                token_budget=budgets.evidence_token_budget,
            )

    for r in responses:
        print(f"search {r.query!r}: {len(r.hits)} hits {r.providers_attempted or ''} replay={r.replay}")
    for s in fetched.sources:
        print(f"  {'ok ' if s.ok else 'ERR'} {s.doc_type:4} {len(s.text):>7} chars  {s.final_url}  {s.error}")
    for k in fetched.skipped:
        print(f"  skip {k.url}  ({k.reason})")
    digest = hashlib.sha256(
        "".join(p.passage_id + p.text for p in retrieval.passages).encode()
    ).hexdigest()[:12]
    print(f"passages: {len(retrieval.passages)}/{retrieval.passages_considered} "
          f"tokens {retrieval.estimated_tokens}/{retrieval.token_budget}  digest {digest}")
    for p in retrieval.passages[:3]:
        print(f"  {p.passage_id} score={p.score} {p.url}\n    {p.text[:160]!r}")
    print(f"trace: {path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="analyst-auditor",
        description="Evidence-gated web research: Analyst + independent Auditor + deterministic gate.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    config = commands.add_parser("config", help="Print effective settings (secrets masked).")
    config.set_defaults(handler=_show_config)
    ping = commands.add_parser("ping", help="Make one live LLM call and print tokens and cost.")
    ping.add_argument("--model", default=None, help="OpenRouter model id (default: settings).")
    ping.set_defaults(handler=_ping)
    collect = commands.add_parser("collect", help="Search, fetch and retrieve for one question.")
    collect.add_argument("--question-id", required=True, help="Snapshot name, e.g. smoke-who.")
    collect.add_argument("--question", required=True)
    collect.add_argument("--query", action="append", required=True, help="Repeat per search query.")
    collect.add_argument("--mode", choices=["live", "record", "replay"], default=None)
    collect.set_defaults(handler=_collect)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.handler(args)


if __name__ == "__main__":
    raise SystemExit(main())
