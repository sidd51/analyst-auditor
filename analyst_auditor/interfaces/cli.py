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
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.handler(args)


if __name__ == "__main__":
    raise SystemExit(main())
