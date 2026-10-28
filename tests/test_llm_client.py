"""LLMClient against recorded OpenRouter responses (no network).

httpx.MockTransport sits under the real openai SDK, so request building and
response parsing are exercised for real; only the socket is replaced.
"""

import copy
import json
from pathlib import Path

import httpx
import pytest

from analyst_auditor.config import Settings
from analyst_auditor.contracts import SpecDraft
from analyst_auditor.llm import LLMClient, LLMError, StructuredOutputError, strict_schema
from analyst_auditor.tracing import MemorySink, Tracer

RECORDED = json.loads(
    (Path(__file__).parent / "fixtures" / "openrouter" / "specify_response.json").read_text()
)


def with_content(content: str, *, finish_reason: str = "stop", usage: dict | None = None) -> dict:
    body = copy.deepcopy(RECORDED)
    body["choices"][0]["message"]["content"] = content
    body["choices"][0]["finish_reason"] = finish_reason
    if usage is not None:
        body["usage"] = usage
    return body


def error(status: int, message: str, headers: dict | None = None) -> httpx.Response:
    return httpx.Response(status, json={"error": {"code": status, "message": message}}, headers=headers)


class Harness:
    def __init__(self, *responses):
        self.queue = list(responses)
        self.requests: list[dict] = []
        self.sleeps: list[float] = []
        self.sink = MemorySink()
        self.tracer = Tracer([self.sink])

        def handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(json.loads(request.content))
            self.headers = request.headers
            item = self.queue.pop(0)
            return item if isinstance(item, httpx.Response) else httpx.Response(200, json=item)

        settings = Settings(_env_file=None, openrouter_api_key="sk-or-test")
        self.client = LLMClient(
            settings, self.tracer,
            http_client=httpx.Client(transport=httpx.MockTransport(handler)),
            sleep=self.sleeps.append,
        )

    def call(self, **overrides):
        kwargs = dict(name="specify", system="sys", user="question", schema=SpecDraft) | overrides
        with self.tracer.trace("test"):
            return self.client.structured(**kwargs)

    @property
    def generations(self):
        return [r for r in self.sink.records if r.kind == "generation"]


def test_recorded_response_parses_and_reports_billed_cost():
    h = Harness(RECORDED)
    result = h.call()

    assert result.value.required_fields[0].field_key == "director_general"
    assert result.usage.input_tokens == 34 and result.usage.output_tokens == 141
    assert result.usage.cost_usd == pytest.approx(0.0003627)
    assert result.usage.cost_source == "billed"
    assert result.attempts == 1
    [gen] = h.generations
    assert gen.attributes["cost_usd"] == pytest.approx(0.0003627)
    assert gen.attributes["model"] == "google/gemini-2.5-flash"


def test_request_asks_for_strict_schema_and_billed_usage():
    h = Harness(RECORDED)
    h.call(model="some/other-model", max_tokens=300)
    [body] = h.requests
    assert body["model"] == "some/other-model"  # model chosen per call
    assert body["max_tokens"] == 300 and body["temperature"] == 0
    assert body["response_format"]["json_schema"]["strict"] is True
    assert body["usage"] == {"include": True}
    assert h.headers["authorization"] == "Bearer sk-or-test"


def test_strict_schema_requires_every_property():
    schema = strict_schema(SpecDraft)
    for obj in [schema, *schema["$defs"].values()]:
        assert obj["additionalProperties"] is False
        assert set(obj["required"]) == set(obj["properties"])


def test_invalid_output_gets_one_repair_with_the_errors():
    bad = json.loads(RECORDED["choices"][0]["message"]["content"])
    bad["required_fields"][0]["field_key"] = "Director General"
    h = Harness(with_content(json.dumps(bad)), RECORDED)

    result = h.call()

    assert result.attempts == 2
    repair = h.requests[1]["messages"]
    assert repair[-2]["role"] == "assistant"
    assert "required_fields.0.field_key" in repair[-1]["content"]
    # Retries cost money too, so the result reports both calls.
    assert result.usage.output_tokens == 141 * 2
    assert len(h.generations) == 2


def test_second_invalid_output_raises():
    h = Harness(with_content("{}"), with_content("{}"))
    with pytest.raises(StructuredOutputError, match="after repair"):
        h.call()
    assert len(h.requests) == 2


def test_truncated_output_is_not_retried():
    h = Harness(with_content('{"entities": [', finish_reason="length"))
    with pytest.raises(StructuredOutputError, match="max_tokens"):
        h.call()
    assert len(h.requests) == 1


def test_code_fence_is_stripped():
    fenced = "```json\n" + RECORDED["choices"][0]["message"]["content"] + "\n```"
    assert Harness(with_content(fenced)).call().attempts == 1


def test_missing_cost_falls_back_to_estimate():
    h = Harness(with_content(RECORDED["choices"][0]["message"]["content"],
                             usage={"prompt_tokens": 1_000_000, "completion_tokens": 0, "total_tokens": 1_000_000}))
    usage = h.call().usage
    assert usage.cost_source == "estimated"
    assert usage.cost_usd == pytest.approx(0.30)


def test_rate_limit_waits_for_retry_after():
    h = Harness(error(429, "slow down", headers={"retry-after": "7"}), RECORDED)
    assert h.call().attempts == 2
    assert h.sleeps == [7.0]


def test_server_error_backs_off_then_succeeds():
    h = Harness(error(502, "bad gateway"), RECORDED)
    assert h.call().attempts == 2
    assert 1.0 <= h.sleeps[0] <= 2.0


def test_empty_choices_is_retried():
    h = Harness(copy.deepcopy(RECORDED) | {"choices": []}, RECORDED)
    assert h.call().attempts == 2


def test_lowers_max_tokens_when_wallet_covers_fewer():
    h = Harness(error(402, "This request requires more credits. You can only afford 800 tokens."), RECORDED)
    h.call(max_tokens=2000)
    assert [r["max_tokens"] for r in h.requests] == [2000, 800]


def test_empty_wallet_fails_without_retry():
    h = Harness(error(402, "Insufficient credits"))
    with pytest.raises(LLMError, match="insufficient credit"):
        h.call()
    assert len(h.requests) == 1


def test_bad_request_fails_without_retry():
    h = Harness(error(400, "invalid schema"))
    with pytest.raises(LLMError, match="non-retryable status 400"):
        h.call()
    assert len(h.requests) == 1


def test_gives_up_after_max_attempts():
    h = Harness(error(503, "down"), error(503, "down"), error(503, "down"))
    with pytest.raises(LLMError, match="no attempts left"):
        h.call()
    assert len(h.requests) == 3 and len(h.sleeps) == 2
