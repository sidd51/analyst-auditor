"""What to do after a failed LLM request, as a pure function.

Keeping the policy free of I/O means every branch is unit-tested without a
network, and the client loop only has to act on the decision.
"""

from __future__ import annotations

import random
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

import openai

MAX_WAIT_SECONDS = 180.0
# Below this, a lowered output cap can't fit a useful structured answer.
MIN_AFFORDABLE_TOKENS = 400


class EmptyCompletion(Exception):
    """HTTP 200 with no choices: OpenRouter's upstream provider failed."""


@dataclass(frozen=True)
class RetryDecision:
    action: Literal["wait", "lower_max_tokens", "give_up"]
    reason: str
    wait_seconds: float = 0.0
    max_tokens: int | None = None


def decide(
    exc: BaseException,
    *,
    attempt: int,
    max_attempts: int,
    max_tokens: int,
    rand: Callable[[], float] = random.random,
) -> RetryDecision:
    """attempt is 1-based: the number of requests already made."""
    if attempt >= max_attempts:
        return RetryDecision("give_up", f"no attempts left ({attempt}/{max_attempts})")

    if isinstance(exc, openai.APIStatusError):
        status = exc.status_code
        text = f"{exc.message} {exc.body}"
        if status == 402:
            return _payment_required(exc, text, max_tokens)
        if status == 429:
            wait = _retry_after(exc, text) or _backoff(attempt, rand)
            return RetryDecision("wait", "rate limited (429)", wait_seconds=wait)
        if status >= 500:
            return RetryDecision("wait", f"server error ({status})", wait_seconds=_backoff(attempt, rand))
        # 400/401/403/404/422: our request or config is wrong, so a retry repeats it.
        return RetryDecision("give_up", f"non-retryable status {status}")

    if isinstance(exc, (openai.APITimeoutError, openai.APIConnectionError, EmptyCompletion)):
        return RetryDecision("wait", type(exc).__name__, wait_seconds=_backoff(attempt, rand))

    return RetryDecision("give_up", f"unexpected {type(exc).__name__}")


def _payment_required(
    exc: openai.APIStatusError, text: str, max_tokens: int
) -> RetryDecision:
    """OpenRouter uses 402 for three different situations."""
    if "in_flight_budget" in text:
        # Credit is reserved by other running requests; it frees up shortly.
        wait = _retry_after(exc, text) or 120.0
        return RetryDecision("wait", "in-flight budget (402)", wait_seconds=min(max(wait, 5.0), MAX_WAIT_SECONDS))
    match = re.search(r"can only afford (\d+)", text, flags=re.IGNORECASE)
    if match:
        affordable = int(match.group(1))
        if MIN_AFFORDABLE_TOKENS <= affordable < max_tokens:
            return RetryDecision("lower_max_tokens", "wallet covers fewer output tokens (402)", max_tokens=affordable)
    return RetryDecision("give_up", "insufficient credit (402)")


def _retry_after(exc: openai.APIStatusError, text: str) -> float | None:
    header = exc.response.headers.get("retry-after") if exc.response is not None else None
    if header and header.strip().isdigit():
        return min(float(header), MAX_WAIT_SECONDS)
    match = re.search(r"Retry-After['\"]?\s*[:=]\s*['\"]?(\d+)", text)
    return min(float(match.group(1)), MAX_WAIT_SECONDS) if match else None


def _backoff(attempt: int, rand: Callable[[], float]) -> float:
    """Exponential backoff with jitter: 2s, 4s, 8s... capped, scaled by 0.5-1.0.

    Jitter spreads out clients that failed together, so they don't retry in
    lockstep and hit the same overloaded server again.
    """
    return min(30.0, 2.0**attempt) * (0.5 + rand() / 2)
