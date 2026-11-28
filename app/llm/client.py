"""One model client wrapper for every agent.

Two tiers, as in the brief: SMALL for routing and extraction, LARGE for
drafting. Every call is tagged with its task and agent and written to the
audit log, which the cost ledger (week 10) will build on.

The provider is pluggable. Only the offline StubProvider exists in week 1:
the brief leaves the model provider open, and tests must run without keys.
A real provider implements `Provider.generate` and is selected through
GAT_MODEL_PROVIDER.
"""
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Protocol

from app.audit import AuditLog
from app.config import Settings, get_settings


class Tier(str, Enum):
    SMALL = "small"
    LARGE = "large"


@dataclass
class ModelRequest:
    model: str
    system: str
    prompt: str
    json_output: bool = False
    # What a deterministic stand-in should return. Real providers ignore it.
    stub: Callable[[], Any] | None = None


@dataclass
class ModelResponse:
    text: str
    model: str
    provider: str
    input_tokens: int = 0
    output_tokens: int = 0
    data: Any = field(default=None)


class Provider(Protocol):
    name: str

    def generate(self, request: ModelRequest) -> ModelResponse: ...


def _approx_tokens(s: str) -> int:
    return max(1, len(s) // 4)


class StubProvider:
    """Deterministic, offline provider. Returns the caller's stub result."""

    name = "stub"

    def generate(self, request: ModelRequest) -> ModelResponse:
        if request.stub is None:
            raise RuntimeError("StubProvider needs a stub callable for every request")
        result = request.stub()
        text = json.dumps(result, ensure_ascii=False) if request.json_output else str(result)
        return ModelResponse(
            text=text,
            model=request.model,
            provider=self.name,
            input_tokens=_approx_tokens(request.system + request.prompt),
            output_tokens=_approx_tokens(text),
            data=result if request.json_output else None,
        )


def build_provider(settings: Settings) -> Provider:
    if settings.model_provider == "stub":
        return StubProvider()
    raise ValueError(
        f"Unknown model provider {settings.model_provider!r}. Only 'stub' is available in week 1."
    )


class ModelClient:
    def __init__(self, audit: AuditLog, settings: Settings | None = None, provider: Provider | None = None):
        self.settings = settings or get_settings()
        self.provider = provider or build_provider(self.settings)
        self.audit = audit

    def model_for(self, tier: Tier) -> str:
        return self.settings.model_small if tier is Tier.SMALL else self.settings.model_large

    def complete(
        self,
        *,
        tier: Tier,
        task_id: str,
        agent: str,
        purpose: str,
        system: str,
        prompt: str,
        json_output: bool = False,
        stub: Callable[[], Any] | None = None,
    ) -> ModelResponse:
        request = ModelRequest(
            model=self.model_for(tier), system=system, prompt=prompt, json_output=json_output, stub=stub
        )
        response = self.provider.generate(request)
        if json_output and response.data is None:
            response.data = json.loads(response.text)
        self.audit.append(
            actor="model_client",
            event_type="model_call",
            task_id=task_id,
            payload={
                "agent": agent,
                "purpose": purpose,
                "tier": tier.value,
                "provider": response.provider,
                "model": response.model,
                "input_tokens": response.input_tokens,
                "output_tokens": response.output_tokens,
            },
        )
        return response
