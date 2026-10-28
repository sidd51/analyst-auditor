import httpx
import openai
import pytest

from analyst_auditor.llm.retry import EmptyCompletion, decide


def status_error(status: int, message: str, headers: dict | None = None) -> openai.APIStatusError:
    request = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
    response = httpx.Response(status, headers=headers, request=request)
    return openai.APIStatusError(message, response=response, body={"message": message})


def run(exc, attempt=1, max_tokens=2000):
    return decide(exc, attempt=attempt, max_attempts=3, max_tokens=max_tokens, rand=lambda: 1.0)


def test_no_attempts_left_always_gives_up():
    assert run(status_error(503, "down"), attempt=3).action == "give_up"


def test_in_flight_budget_waits_and_clamps():
    assert run(status_error(402, "in_flight_budget exceeded", {"retry-after": "1"})).wait_seconds == 5.0
    assert run(status_error(402, "in_flight_budget exceeded")).wait_seconds == 120.0
    assert run(status_error(402, "in_flight_budget, Retry-After: 900")).wait_seconds == 180.0


@pytest.mark.parametrize("affordable,action", [(800, "lower_max_tokens"), (300, "give_up"), (5000, "give_up")])
def test_affordable_tokens_must_be_useful_and_lower(affordable, action):
    assert run(status_error(402, f"can only afford {affordable}")).action == action


def test_backoff_grows_and_is_capped():
    waits = [run(EmptyCompletion(), attempt=a).wait_seconds for a in (1, 2)]
    assert waits == [2.0, 4.0]
    big = decide(EmptyCompletion(), attempt=9, max_attempts=99, max_tokens=1, rand=lambda: 1.0)
    assert big.wait_seconds == 30.0


def test_timeouts_are_retried():
    request = httpx.Request("POST", "https://openrouter.ai")
    assert run(openai.APITimeoutError(request)).action == "wait"


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
def test_client_errors_are_not_retried(status):
    assert run(status_error(status, "nope")).action == "give_up"
