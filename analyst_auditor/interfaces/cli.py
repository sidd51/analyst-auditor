"""Command line entry point. `research` is added in P5, once the pipeline exists."""

from __future__ import annotations

import argparse
import json
import sys

from analyst_auditor.config import load_settings


def _show_config(_: argparse.Namespace) -> int:
    settings = load_settings()
    # SecretStr fields serialise as "**********", so this is safe to print.
    print(json.dumps(settings.model_dump(mode="json"), indent=2))
    print(f"langfuse_enabled: {settings.langfuse_enabled}", file=sys.stderr)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="analyst-auditor",
        description="Evidence-gated web research: Analyst + independent Auditor + deterministic gate.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    config = commands.add_parser("config", help="Print effective settings (secrets masked).")
    config.set_defaults(handler=_show_config)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.handler(args)


if __name__ == "__main__":
    raise SystemExit(main())
