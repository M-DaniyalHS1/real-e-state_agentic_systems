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
# json turns data into text (for the fake AI's JSON answers).
import json
# Callable = a function.
from collections.abc import Callable
# Enum = a fixed list of choices (here SMALL or LARGE).
from enum import Enum
# Any = any type; Protocol = "a shape to follow".
from typing import Any, Protocol

# The tamper-proof diary.
from app.audit import AuditLog
# The settings.
from app.config import Settings, get_settings
# The cost ledger.
from app.cost import CostLedger
# Each company's fact card.
from app.llm.presets import preset_for
# The real connectors and helpers.
from app.llm.providers import AnthropicProvider, OpenAICompatibleProvider, api_key_for, parse_json_reply
# The "stop, retrying will not help" error.
from app.llm.retry import ProviderError
# The question and answer envelopes.
from app.llm.types import ModelRequest, ModelResponse
# Task = a job (to know its type).
from app.models import Task


# The two model sizes.
class Tier(str, Enum):
    """Which size of model to use: SMALL (cheap, simple jobs) or LARGE (writing)."""

    SMALL = "small"
    LARGE = "large"


# The shape every connector must have.
class Provider(Protocol):
    """The shape every model company's connector must have (a `generate` method)."""

    # The company's name, e.g. "groq".
    name: str

    def generate(self, request: ModelRequest) -> ModelResponse: ...


# Helper: guess a token count (used by the fake AI).
def _approx_tokens(s: str) -> int:
    """Rough token count: about one token for every 4 characters."""
    return max(1, len(s) // 4)


# The offline fake AI used by tests and the default demo.
class StubProvider:
    """Deterministic, offline provider. Returns the caller's stub result."""

    name = "stub"

    # Answer one question.
    def generate(self, request: ModelRequest) -> ModelResponse:
        # Every question must come with the answer the fake should give.
        if request.stub is None:
            raise RuntimeError("StubProvider needs a stub callable for every request")
        # Get that answer.
        result = request.stub()
        # As JSON text if JSON was asked for, else plain text.
        text = json.dumps(result, ensure_ascii=False) if request.json_output else str(result)
        # Build the reply envelope with guessed token counts.
        return ModelResponse(
            text=text,
            model=request.model,
            provider=self.name,
            input_tokens=_approx_tokens(request.system + request.prompt),
            output_tokens=_approx_tokens(text),
            data=result if request.json_output else None,
        )


# The error raised when a task has spent its budget.
class BudgetExceeded(RuntimeError):
    """A task already spent its budget (GAT_TASK_BUDGET_USD), so no more model calls."""


# Pick and build the connector named in GAT_MODEL_PROVIDER.
def build_provider(settings: Settings) -> Provider:
    """Create the connector for the provider named in GAT_MODEL_PROVIDER."""
    # Step 1: look up the provider's ready-made settings (address, key name...).
    preset = preset_for(settings.model_provider)
    # "stub": the offline fake AI.
    if preset.kind == "stub":
        return StubProvider()

    # Step 2: find its API key. Ollama runs on your own computer and needs none.
    key = api_key_for(settings, preset)
    # A key is needed but missing: stop with a helpful message.
    if preset.key_setting and not key:
        where = ""
        if preset.signup_url:
            where = f" Get one{' free' if preset.free else ''} at {preset.signup_url}"
        raise ProviderError(
            f"GAT_MODEL_PROVIDER={settings.model_provider} needs an API key in "
            f"GAT_{preset.key_setting.upper()} (put it in your .env file).{where}"
        )

    # Step 3: build the right connector.
    # Claude has its own connector.
    if preset.kind == "anthropic":
        return AnthropicProvider(key, settings)
    # Everyone else: the OpenAI-style connector at the company's address.
    base_url = settings.model_base_url or preset.base_url
    if not base_url:
        raise ProviderError(f"GAT_MODEL_PROVIDER={settings.model_provider} needs GAT_MODEL_BASE_URL.")
    return OpenAICompatibleProvider(settings.model_provider, base_url, key, settings, json_mode=preset.json_mode)


# The client agents actually use.
class ModelClient:
    """The client agents use to ask the model something. Every call is logged."""

    # Set up: settings, connector, diary and cost ledger.
    def __init__(self, audit: AuditLog, settings: Settings | None = None, provider: Provider | None = None):
        # The settings given, or the normal ones.
        self.settings = settings or get_settings()
        # The connector given (tests pass a fake), or the one from settings.
        self.provider = provider or build_provider(self.settings)
        # The diary.
        self.audit = audit
        # The cost ledger, using the same database session.
        self.ledger = CostLedger(audit.session, self.settings)
        # Every call made since start_task(), kept in memory. If the agent
        # then crashes, the orchestrator undoes the agent's unsaved work,
        # which would also undo these cost rows. restore_after_rollback()
        # writes them again, because the money was spent either way.
        self.recent: list[dict[str, Any]] = []

    # Start a fresh list of calls for the next task.
    def start_task(self) -> None:
        """Forget the calls of the previous task (called before each agent run)."""
        self.recent = []

    # Write lost cost rows again after an agent crashed.
    def restore_after_rollback(self) -> None:
        """Write the cost rows (and their audit lines) that a rollback just threw away."""
        for call in self.recent:
            self._record(call, restored=True)
        self.recent = []

    # Which model name to use for SMALL or LARGE.
    def model_for(self, tier: Tier) -> str:
        """The model name to use for a tier, taken from settings."""
        return self.settings.model_small if tier is Tier.SMALL else self.settings.model_large

    # Ask the AI one question. Every value must be given by name (the "*").
    def complete(
        self,
        *,
        # SMALL or LARGE.
        tier: Tier,
        # Which task and which agent is asking, and why (all written in the diary).
        task_id: str,
        agent: str,
        purpose: str,
        # Standing instructions and the question.
        system: str,
        prompt: str,
        # True to ask for a structured (JSON) answer.
        json_output: bool = False,
        # The answer the offline fake AI gives instead.
        stub: Callable[[], Any] | None = None,
    ) -> ModelResponse:
        """Ask the model, then write who asked and how much it cost (audit log and cost ledger)."""
        # Step 1: if this task has a budget and has used it up, refuse the call.
        # The per-task budget (None = no limit).
        budget = self.settings.task_budget_usd
        if budget is not None:
            # How much this task has spent so far.
            spent = self.ledger.task_cost(task_id)
            # Used up: note it in the diary and refuse.
            if spent >= budget:
                self.audit.append(actor="model_client", event_type="budget_exceeded", task_id=task_id,
                                  payload={"agent": agent, "purpose": purpose, "spent_usd": spent,
                                           "budget_usd": budget})
                raise BudgetExceeded(f"task {task_id} has spent USD {spent:.6f} of its USD {budget} budget")

        # Step 2: send the request to the model company (today: the offline stub).
        # Fill in the question envelope.
        request = ModelRequest(
            model=self.model_for(tier), system=system, prompt=prompt, json_output=json_output, stub=stub
        )
        # Send it and wait for the reply.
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
        # Find the task (to record its type).
        task = self.audit.session.get(Task, task_id)
        # Everything we record about this call.
        call = {"task_id": task_id, "task_type": task.type if task is not None else None, "agent": agent,
                "purpose": purpose, "tier": tier.value, "provider": response.provider, "model": response.model,
                "input_tokens": response.input_tokens, "output_tokens": response.output_tokens}
        # Keep it in memory too (see restore_after_rollback).
        self.recent.append(call)
        # Save the cost row and diary line, then return the reply.
        self._record(call)
        return response

    # Helper: save one call's cost row and diary line.
    def _record(self, call: dict[str, Any], restored: bool = False) -> None:
        """Price one call, add it to the cost ledger and write its audit log line."""
        # Price it and add it to the cost ledger.
        row = self.ledger.record(**call)
        # The diary details (task id is stored separately).
        payload = {k: v for k, v in call.items() if k not in ("task_id", "task_type")}
        # Include the cost.
        payload["cost_usd"] = row.cost_usd
        # Mark rows re-written after a crash.
        if restored:
            payload["restored_after_failure"] = True
        # Write the diary line.
        self.audit.append(actor="model_client", event_type="model_call", task_id=call["task_id"], payload=payload)
