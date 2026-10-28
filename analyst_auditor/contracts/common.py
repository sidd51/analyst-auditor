"""Base classes and shared types for every stage contract."""

from __future__ import annotations

from typing import Annotated, Literal
from urllib.parse import urlparse

from pydantic import AfterValidator, BaseModel, ConfigDict, StringConstraints


class Contract(BaseModel):
    """A record one stage hands to the next.

    frozen: a later stage can't quietly rewrite an earlier stage's output.
    extra="forbid": an unexpected field is an error, not silently kept.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")


class LLMOutput(Contract):
    """The schema an LLM must fill. Treated as untrusted input.

    Every LLM-facing model is named *Draft. Python validates a draft and turns
    it into a trusted record (e.g. DraftClaim -> Claim after quote-lock).
    extra="forbid" also emits `additionalProperties: false`, which strict
    structured-output modes require.
    """


def _require_web_url(value: str) -> str:
    url = value.strip()
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"expected an http(s) URL, got {value!r}")
    return url


WebUrl = Annotated[str, AfterValidator(_require_web_url)]

# Stable snake_case key for a field, e.g. "headquarters_city". Memory looks
# facts up by exact (entity, field_key), so the format is enforced here.
FieldKey = Annotated[
    str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")
]

NonEmpty = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]

Verdict = Literal["SUPPORTED", "UNSUPPORTED", "CONTRADICTED", "UNCITED"]
