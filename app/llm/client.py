"""The one door through which every agent talks to the AI language model.

What it does: agents never call an AI model directly. They ask this client,
which picks the right model, sends the request, and writes a line in the
audit log saying who asked, why, and how many "tokens" (roughly, words) it
used. That record is what lets us measure cost later.

Small and large models: a cheap SMALL model does easy jobs, like reading
"3 bed flat in Gulberg under 2 crore" and pulling out the area and budget.
A stronger LARGE model writes the actual reply to the customer.

Which AI answers is one setting, GAT_MODEL_PROVIDER:
  - "stub" (the default): an offline stand-in with fixed, predictable
    answers, so tests run offline and free;
  - "groq", "gemini" or "ollama": free models for development;
  - "anthropic": paid Claude models for the public version.
build_provider() below reads the setting; the connectors themselves are in
providers.py and their default model names in presets.py. Agents do not
change at all when you switch.

Two tiers, as in the brief: SMALL for routing and extraction, LARGE for
drafting. Every call is tagged with its task and agent and written to the
audit log and the cost ledger.

Cost ledger (week 10): after every call the client also prices it (with
the per-model price table in settings, see app/cost/prices.py) and writes
one row to the cost ledger (app/cost/ledger.py), tagged with the task, the
task type and the agent. The audit log line gets the cost too. If a
per-task budget is set (GAT_TASK_BUDGET_USD), a task that has already spent
it is refused its next call.
"""
import json
from collections.abc import Callable
from enum import Enum
from typing import Any, Protocol

from app.audit import AuditLog
from app.config import Settings, get_settings
from app.cost import CostLedger
from app.llm.presets import preset_for
from app.llm.providers import AnthropicProvider, OpenAICompatibleProvider, api_key_for, parse_json_reply
from app.llm.retry import ProviderError
from app.llm.types import ModelRequest, ModelResponse
from app.models import Task


class Tier(str, Enum):
    """Which size of model to use: SMALL (cheap, simple jobs) or LARGE (writing)."""

    SMALL = "small"
    LARGE = "large"


class Provider(Protocol):
    """The shape every model company's connector must have (a `generate` method)."""

    name: str

    def generate(self, request: ModelRequest) -> ModelResponse: ...


def _approx_tokens(s: str) -> int:
    """Rough token count: about one token for every 4 characters."""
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


class BudgetExceeded(RuntimeError):
    """A task already spent its budget (GAT_TASK_BUDGET_USD), so no more model calls."""


def build_provider(settings: Settings) -> Provider:
    """Create the connector for the provider named in GAT_MODEL_PROVIDER."""
    # Step 1: look up the provider's ready-made settings (address, key name...).
    preset = preset_for(settings.model_provider)
    if preset.kind == "stub":
        return StubProvider()

    # Step 2: find its API key. Ollama runs on your own computer and needs none.
    key = api_key_for(settings, preset)
    if preset.key_setting and not key:
        where = ""
        if preset.signup_url:
            where = f" Get one{' free' if preset.free else ''} at {preset.signup_url}"
        raise ProviderError(
            f"GAT_MODEL_PROVIDER={settings.model_provider} needs an API key in "
            f"GAT_{preset.key_setting.upper()} (put it in your .env file).{where}"
        )

    # Step 3: build the right connector.
    if preset.kind == "anthropic":
        return AnthropicProvider(key, settings)
    base_url = settings.model_base_url or preset.base_url
    if not base_url:
        raise ProviderError(f"GAT_MODEL_PROVIDER={settings.model_provider} needs GAT_MODEL_BASE_URL.")
    return OpenAICompatibleProvider(settings.model_provider, base_url, key, settings, json_mode=preset.json_mode)


class ModelClient:
    """The client agents use to ask the model something. Every call is logged."""

    def __init__(self, audit: AuditLog, settings: Settings | None = None, provider: Provider | None = None):
        self.settings = settings or get_settings()
        self.provider = provider or build_provider(self.settings)
        self.audit = audit
        self.ledger = CostLedger(audit.session, self.settings)
        # Every call made since start_task(), kept in memory. If the agent
        # then crashes, the orchestrator undoes the agent's unsaved work,
        # which would also undo these cost rows. restore_after_rollback()
        # writes them again, because the money was spent either way.
        self.recent: list[dict[str, Any]] = []

    def start_task(self) -> None:
        """Forget the calls of the previous task (called before each agent run)."""
        self.recent = []

    def restore_after_rollback(self) -> None:
        """Write the cost rows (and their audit lines) that a rollback just threw away."""
        for call in self.recent:
            self._record(call, restored=True)
        self.recent = []

    def model_for(self, tier: Tier) -> str:
        """The model name to use for a tier, taken from settings."""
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
        """Ask the model, then write who asked and how much it cost (audit log and cost ledger)."""
        # Step 1: if this task has a budget and has used it up, refuse the call.
        budget = self.settings.task_budget_usd
        if budget is not None:
            spent = self.ledger.task_cost(task_id)
            if spent >= budget:
                self.audit.append(actor="model_client", event_type="budget_exceeded", task_id=task_id,
                                  payload={"agent": agent, "purpose": purpose, "spent_usd": spent,
                                           "budget_usd": budget})
                raise BudgetExceeded(f"task {task_id} has spent USD {spent:.6f} of its USD {budget} budget")

        # Step 2: send the request to the model company (today: the offline stub).
        request = ModelRequest(
            model=self.model_for(tier), system=system, prompt=prompt, json_output=json_output, stub=stub
        )
        response = self.provider.generate(request)
        # If we asked for structured data (JSON), turn the reply text into data.
        # A real model may answer with something that is not JSON at all. Then
        # we note it in the audit log and pass an empty dict on: every agent
        # checks the fields it gets, so missing ones just count as "unknown".
        if json_output and response.data is None:
            response.data = parse_json_reply(response.text)
            if response.data is None:
                self.audit.append(actor="model_client", event_type="model_reply_not_json", task_id=task_id,
                                  payload={"agent": agent, "purpose": purpose, "model": response.model,
                                           "reply_start": response.text[:200]})
                response.data = {}

        # Step 3: write it down: one cost ledger row and one audit log line.
        task = self.audit.session.get(Task, task_id)
        call = {"task_id": task_id, "task_type": task.type if task is not None else None, "agent": agent,
                "purpose": purpose, "tier": tier.value, "provider": response.provider, "model": response.model,
                "input_tokens": response.input_tokens, "output_tokens": response.output_tokens}
        self.recent.append(call)
        self._record(call)
        return response

    def _record(self, call: dict[str, Any], restored: bool = False) -> None:
        """Price one call, add it to the cost ledger and write its audit log line."""
        row = self.ledger.record(**call)
        payload = {k: v for k, v in call.items() if k not in ("task_id", "task_type")}
        payload["cost_usd"] = row.cost_usd
        if restored:
            payload["restored_after_failure"] = True
        self.audit.append(actor="model_client", event_type="model_call", task_id=call["task_id"], payload=payload)
