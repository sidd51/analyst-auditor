"""One client for every LLM role: OpenRouter via the openai SDK (ADR-006).

Each call:
- picks its model (the default, or one chosen by the routing policy),
- asks for strict JSON-schema output and validates it with Pydantic,
- retries transport and credit errors per `retry.decide`, plus one
  "repair" retry when the output fails validation,
- reports tokens and cost to the Tracer, including the cost of retries.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Generic, Literal, Protocol, TypeVar

import httpx
import openai
from openai.lib._pydantic import to_strict_json_schema
from pydantic import ValidationError

from analyst_auditor.config import Settings
from analyst_auditor.contracts.common import LLMOutput
from analyst_auditor.llm.retry import EmptyCompletion, decide
from analyst_auditor.tracing import Tracer

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
MAX_REPAIRS = 1

T = TypeVar("T", bound=LLMOutput)


class LLMError(RuntimeError):
    pass


class StructuredOutputError(LLMError):
    """The model's output still didn't match the schema after the repair retry."""


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    # billed: OpenRouter reported the charge. estimated: computed from the
    # fallback prices in Settings, because the response had no cost.
    cost_source: Literal["billed", "estimated"] = "billed"

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cost_usd=round(self.cost_usd + other.cost_usd, 8),
            cost_source="estimated" if "estimated" in (self.cost_source, other.cost_source) else "billed",
        )


@dataclass(frozen=True)
class LLMResult(Generic[T]):
    value: T
    model: str
    usage: Usage
    latency_ms: float
    attempts: int
    generation_id: str = ""


class StructuredLLM(Protocol):
    """What stages depend on. LLMClient implements it; tests pass a fake."""

    def structured(
        self, *, name: str, system: str, user: str, schema: type[T],
        model: str | None = None, max_tokens: int | None = None,
        context: dict[str, Any] | None = None,
    ) -> LLMResult[T]: ...


def strict_schema(schema: type[LLMOutput]) -> dict[str, Any]:
    """JSON schema in the form strict mode requires: every property listed as
    required (optional ones become nullable) and additionalProperties false."""
    return to_strict_json_schema(schema)


class LLMClient:
    def __init__(
        self,
        settings: Settings,
        tracer: Tracer,
        *,
        http_client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.settings = settings
        self.tracer = tracer
        self._sleep = sleep
        self._client = openai.OpenAI(
            api_key=settings.require_openrouter_key(),
            base_url=OPENROUTER_BASE_URL,
            # Retries live in one place (retry.decide) so every one is traced.
            max_retries=0,
            timeout=settings.llm_timeout_seconds,
            http_client=http_client,
            default_headers={
                "HTTP-Referer": "https://github.com/sidd51/analyst-auditor",
                "X-Title": "Analyst-Auditor",
            },
        )

    def structured(
        self,
        *,
        name: str,
        system: str,
        user: str,
        schema: type[T],
        model: str | None = None,
        max_tokens: int | None = None,
        context: dict[str, Any] | None = None,
    ) -> LLMResult[T]:
        """One logical call. `name` is the role (specify, analyst, auditor...).

        `context` goes to Pydantic validation, so a schema's validators can
        check the output against run facts (e.g. the planner's allowed target
        ids). Those errors get the same repair retry as type errors.
        """
        model = model or self.settings.default_model
        max_tokens = max_tokens or self.settings.budgets.max_model_output_tokens
        messages: list[dict[str, str]] = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        response_format = {
            "type": "json_schema",
            "json_schema": {"name": schema.__name__, "strict": True, "schema": strict_schema(schema)},
        }

        total = Usage()
        attempts = repairs = 0
        started = time.perf_counter()
        while True:
            attempts += 1
            call_started = time.perf_counter()
            try:
                response = self._client.chat.completions.create(
                    model=model,
                    messages=messages,
                    response_format=response_format,
                    temperature=0,
                    max_tokens=max_tokens,
                    # Ask OpenRouter to report the billed cost in `usage`.
                    extra_body={"usage": {"include": True}},
                )
                if not response.choices:
                    raise EmptyCompletion("response had no choices")
            except (openai.APIError, EmptyCompletion) as exc:
                decision = decide(
                    exc, attempt=attempts, max_attempts=self.settings.llm_max_attempts,
                    max_tokens=max_tokens,
                )
                if decision.action == "give_up":
                    raise LLMError(f"{name}: {decision.reason}: {exc}") from exc
                if decision.action == "lower_max_tokens":
                    max_tokens = decision.max_tokens
                self._sleep(decision.wait_seconds)
                continue

            usage = self._usage(response.usage, model)
            total += usage
            choice = response.choices[0]
            content = choice.message.content or ""
            self.tracer.generation(
                name, model=response.model or model,
                input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
                cost_usd=usage.cost_usd, latency_ms=(time.perf_counter() - call_started) * 1000,
                cost_source=usage.cost_source, attempt=attempts, schema=schema.__name__,
                finish_reason=choice.finish_reason, generation_id=response.id,
                input=messages, output=content,
            )

            if choice.finish_reason == "length":
                # Asking again with the same cap would truncate again.
                raise StructuredOutputError(f"{name}: output hit max_tokens={max_tokens}")
            try:
                value = schema.model_validate_json(_strip_code_fence(content), context=context)
            except ValidationError as exc:
                if repairs >= MAX_REPAIRS:
                    raise StructuredOutputError(f"{name}: invalid output after repair: {exc}") from exc
                repairs += 1
                # Show the model its own output and the exact errors. This is
                # cheaper and more reliable than resampling blind.
                messages = [
                    *messages,
                    {"role": "assistant", "content": content},
                    {"role": "user", "content": _repair_prompt(exc)},
                ]
                continue

            return LLMResult(
                value=value, model=response.model or model, usage=total,
                latency_ms=(time.perf_counter() - started) * 1000,
                attempts=attempts, generation_id=response.id,
            )

    def _usage(self, usage: Any, model: str) -> Usage:
        if usage is None:
            return Usage(cost_source="estimated")
        input_tokens = usage.prompt_tokens or 0
        output_tokens = usage.completion_tokens or 0
        billed = (usage.model_extra or {}).get("cost")
        if billed is not None:
            return Usage(input_tokens, output_tokens, round(float(billed), 8), "billed")
        estimated = (
            input_tokens * self.settings.input_usd_per_million
            + output_tokens * self.settings.output_usd_per_million
        ) / 1_000_000
        return Usage(input_tokens, output_tokens, round(estimated, 8), "estimated")


def _strip_code_fence(content: str) -> str:
    """Some providers wrap JSON in ```json fences even in JSON mode."""
    match = re.fullmatch(r"\s*```(?:json)?\s*(.*?)\s*```\s*", content, flags=re.DOTALL)
    return match.group(1) if match else content


def _repair_prompt(exc: ValidationError) -> str:
    errors = [
        {"loc": ".".join(str(p) for p in e["loc"]), "msg": e["msg"]}
        for e in exc.errors(include_url=False)[:10]
    ]
    return (
        "Your previous output failed schema validation with these errors:\n"
        f"{json.dumps(errors, indent=1)}\n"
        "Return the corrected JSON object only."
    )
