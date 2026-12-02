"""Connectors to real AI model companies (Groq, Gemini, Ollama, Anthropic Claude).

What it does: each connector ("provider") takes one ModelRequest (system
instructions + the question), sends it to the company over the internet,
and returns a ModelResponse (the reply text + how many tokens were used).
Agents never see which company answered; they only talk to ModelClient in
client.py, which picks the provider named in GAT_MODEL_PROVIDER.

Two connectors cover everything:
  - OpenAICompatibleProvider: Groq, Gemini, Ollama and similar companies all
    accept the same "chat completions" format, so one class serves them all.
  - AnthropicProvider: Claude, using Anthropic's official Python library
    (`pip install anthropic`, or `pip install -e ".[anthropic]"`).

Both retry on "too many requests" and busy-server errors (see retry.py).

JSON replies: some agents need structured data back, e.g. the lead
qualifier wants {"area": "DHA Phase 6", "budget_max_pkr": 45000000, ...}.
Real models sometimes wrap it in ```json fences or add a sentence.
parse_json_reply() digs the JSON object out. The agents then check every
value anyway, because model output is never trusted.
"""
# json turns text into data and back.
import json
# re finds patterns in text (e.g. ``` fences).
import re
# Callable = a function.
from collections.abc import Callable
# Any = any type.
from typing import Any

# httpx sends requests over the internet.
import httpx

# The settings (timeouts, retries, temperature...).
from app.config import Settings
# A company's fact card.
from app.llm.presets import Preset
# Error types and the retry helper.
from app.llm.retry import ProviderError, RetryableError, call_with_retries
# The question and answer envelopes.
from app.llm.types import ModelRequest, ModelResponse

# Added to the system instructions whenever we need structured data back.
# (Groq's JSON mode also requires the word "json" to appear in the messages.)
JSON_INSTRUCTION = "Reply with one valid json object only: no other text, no code fences."


# Dig a JSON object out of an AI reply.
def parse_json_reply(text: str) -> Any | None:
    """Turn a model's reply into data. Returns None if no JSON can be found."""
    # Remove spaces at both ends.
    s = text.strip()
    # Step 1: remove ```json ... ``` fences if the model added them.
    fence = re.match(r"^```[a-zA-Z]*\s*(.*?)\s*```$", s, re.DOTALL)
    if fence:
        s = fence.group(1)
    # Step 2: try the whole text.
    try:
        return json.loads(s)
    except ValueError:
        pass
    # Step 3: try the part from the first "{" to the last "}"
    # (for replies like 'Sure! {"area": "DHA"} Hope that helps.').
    start, end = s.find("{"), s.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(s[start:end + 1])
        except ValueError:
            pass
    return None


# Helper: add the "reply in JSON" line when needed.
def _system_text(request: ModelRequest) -> str:
    """The system instructions, plus the 'reply in JSON' line when data is wanted."""
    return f"{request.system}\n\n{JSON_INSTRUCTION}" if request.json_output else request.system


# Helper: shorten long error texts.
def _short(text: str, limit: int = 300) -> str:
    """Cut a long error message down so logs stay readable."""
    return text if len(text) <= limit else text[:limit] + "..."


# The connector for Groq, Gemini, Ollama and similar companies.
class OpenAICompatibleProvider:
    """Talks to any company that speaks the OpenAI "chat completions" format (Groq, Gemini, Ollama...)."""

    # Set up: name, web address, key, settings, JSON mode, and optional test helpers.
    def __init__(
        self,
        name: str,
        base_url: str,
        api_key: str | None,
        settings: Settings,
        json_mode: bool = False,
        http: httpx.Client | None = None,
        sleep: Callable[[float], None] | None = None,
    ):
        # Remember everything (the address without a trailing "/").
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.settings = settings
        self.json_mode = json_mode
        # Tests pass a fake http client so nothing goes on the internet.
        self.http = http or httpx.Client(timeout=settings.model_timeout_seconds)
        self.sleep = sleep

    # The key is sent as "Bearer <key>" (only if there is one).
    def _headers(self) -> dict[str, str]:
        """The request headers: the API key goes in 'Authorization'."""
        return {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}

    # Send one request to the company.
    def _send(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        """Send one HTTP request and sort the answer into success, retry, or stop."""
        # Send it...
        try:
            r = self.http.request(method, f"{self.base_url}{path}", json=body, headers=self._headers())
        # ...took too long: worth retrying...
        except httpx.TimeoutException as err:
            raise RetryableError(f"{self.name}: no answer in time") from err
        # ...network trouble: worth retrying.
        except httpx.TransportError as err:
            raise RetryableError(f"{self.name}: network problem ({err.__class__.__name__})") from err
        # 429 = too many requests; 5xx = the company's server had a problem. Both: wait and retry.
        if r.status_code == 429 or r.status_code >= 500:
            raise RetryableError(f"{self.name} answered {r.status_code}", retry_after=_retry_after(r))
        # 401/403 = wrong key: retrying will not help.
        if r.status_code in (401, 403):
            raise ProviderError(f"{self.name} rejected the API key ({r.status_code}). Check the key in your .env file.")
        # 400 "json_validate_failed": we asked for JSON, but the model wrote
        # something else (for example "I'm sorry, but I can't comply with
        # that." after reading an attack). That is the model's ANSWER, not a
        # broken connection, so hand it back instead of stopping everything.
        if r.status_code == 400 and "json_validate_failed" in r.text:
            raise JsonNotProduced(self.name, _failed_generation(r))
        # Any other error: stop with the company's message.
        if r.status_code >= 400:
            raise ProviderError(f"{self.name} answered {r.status_code}: {_short(r.text)}")
        # Success: return the reply as data.
        return r.json()

    # Helper: run a request with the retry settings.
    def _with_retries(self, fn: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        """Run fn with the retry settings from config."""
        # Settings: how many retries, first wait, longest wait.
        s = self.settings
        kwargs: dict[str, Any] = {"max_retries": s.model_max_retries, "base_delay": s.model_retry_base_seconds,
                                  "max_wait": s.model_retry_max_wait_seconds}
        # Tests pass a fake pause.
        if self.sleep is not None:
            kwargs["sleep"] = self.sleep
        return call_with_retries(fn, **kwargs)

    # Ask one question (OpenAI-style).
    def generate(self, request: ModelRequest) -> ModelResponse:
        """Ask the model one question and return its reply."""
        # Step 1: build the message in the shared chat format.
        body: dict[str, Any] = {
            "model": request.model,
            "messages": [
                {"role": "system", "content": _system_text(request)},
                {"role": "user", "content": request.prompt},
            ],
            "max_tokens": self.settings.model_max_output_tokens,
            # Low temperature = less random, so runs are easier to compare.
            "temperature": self.settings.model_temperature,
        }
        if request.json_output and self.json_mode:
            body["response_format"] = {"type": "json_object"}
        # The gpt-oss models "think" before answering, and that thinking uses up
        # the same token allowance as the reply. Asking for "low" effort keeps
        # the thinking short, so the reply is not cut off and comes back faster.
        if request.model.startswith("openai/gpt-oss"):
            body["reasoning_effort"] = "low"

        # Step 2: send it, retrying on rate limits and busy servers.
        try:
            data = self._with_retries(lambda: self._send("POST", "/chat/completions", body))
        except JsonNotProduced as no_json:
            # The model answered with plain text instead of JSON (often a refusal).
            # Return that text with no data. The model client logs it as
            # "model_reply_not_json" and the agent treats the answer as "unknown",
            # exactly like any other reply that is not JSON.
            return ModelResponse(text=no_json.text, model=request.model, provider=self.name,
                                 input_tokens=0, output_tokens=0, data=None)

        # Step 3: read the reply text and the token counts.
        try:
            text = data["choices"][0]["message"].get("content") or ""
        except (KeyError, IndexError, TypeError, AttributeError) as err:
            raise ProviderError(f"{self.name} sent a reply we could not read: {_short(json.dumps(data))}") from err
        usage = data.get("usage") or {}
        return ModelResponse(
            text=text,
            model=data.get("model") or request.model,
            provider=self.name,
            input_tokens=int(usage.get("prompt_tokens") or 0),
            output_tokens=int(usage.get("completion_tokens") or 0),
            data=parse_json_reply(text) if request.json_output else None,
        )

    # List the company's model names.
    def list_models(self) -> list[str]:
        """The model names this company offers right now (used by `python -m app.llm.check --list`)."""
        data = self._with_retries(lambda: self._send("GET", "/models"))
        return sorted(m.get("id", "") for m in data.get("data", []))


# Raised by _send when the company refused the reply because it was not JSON.
class JsonNotProduced(ProviderError):
    """We asked for JSON and the model wrote plain text instead (Groq answers 400 json_validate_failed)."""

    def __init__(self, provider: str, text: str):
        # Keep the message short and readable, like the other errors.
        super().__init__(f"{provider}: the model did not reply in JSON")
        # What the model wrote instead, e.g. "I'm sorry, but I can't comply with that."
        self.text = text


# Read what the model wrote, from a "json_validate_failed" error.
def _failed_generation(r: httpx.Response) -> str:
    """The model's own text from the error body (Groq puts it in error.failed_generation), or ''."""
    # The body looks like {"error": {"code": "json_validate_failed", "failed_generation": "..."}}.
    try:
        error = r.json().get("error") or {}
    except ValueError:
        return ""
    # Only accept plain text; anything else counts as "nothing written".
    text = error.get("failed_generation") if isinstance(error, dict) else None
    return text if isinstance(text, str) else ""


# Read "retry-after" from the company's answer.
def _retry_after(r: httpx.Response) -> float | None:
    """Read the 'retry-after' header (seconds to wait), if the company sent one."""
    value = r.headers.get("retry-after")
    try:
        return float(value) if value is not None else None
    except ValueError:
        return None


# Claude models that accept Anthropic's server-side "fallbacks" option: if the
# model declines a request on safety grounds, Anthropic re-runs it on another
# model in the same call. Haiku has no fallback, so it is not listed.
_FALLBACK_MODELS = ("claude-sonnet-5-5", "claude-opus-5-5", "claude-fable-5-2", "claude-fable-5-1", "claude-opus-5")
# The name of that Anthropic feature.
_FALLBACK_BETA = "server-side-fallback-2026-07-01"


# The connector for Claude.
class AnthropicProvider:
    """Talks to Anthropic Claude using the official `anthropic` Python library."""

    # Its name.
    name = "anthropic"

    # Set up the Claude connector (tests pass a fake client).
    def __init__(self, api_key: str | None, settings: Settings, client: Any = None):
        self.settings = settings
        if client is None:
            # Step 1: load the library only when Claude is actually chosen,
            # so the project still runs without it installed.
            try:
                import anthropic
            except ImportError as err:
                raise ProviderError(
                    "The anthropic library is not installed. Run: pip install -e \".[anthropic]\""
                ) from err
            # The library retries rate limits (429) and server errors (5xx)
            # itself, waiting longer each time. We tell it how many times.
            client = anthropic.Anthropic(api_key=api_key, max_retries=settings.model_max_retries,
                                         timeout=settings.model_timeout_seconds)
        # Remember the client.
        self.client = client

    # Ask Claude one question.
    def generate(self, request: ModelRequest) -> ModelResponse:
        """Ask Claude one question and return its reply."""
        # The Anthropic library (for its error types).
        import anthropic

        # Step 1: build the request.
        kwargs: dict[str, Any] = {
            "model": request.model,
            "max_tokens": self.settings.model_max_output_tokens,
            "system": _system_text(request),
            "messages": [{"role": "user", "content": request.prompt}],
        }
        # "effort" says how hard Claude should think. Our jobs are short, so
        # "low" keeps them fast and cheap. Set GAT_ANTHROPIC_EFFORT empty for
        # older models that do not accept it.
        if self.settings.anthropic_effort:
            kwargs["output_config"] = {"effort": self.settings.anthropic_effort}

        # Step 2: send it. Models that support it get the safety fallback.
        try:
            if self.settings.anthropic_fallbacks and request.model in _FALLBACK_MODELS:
                resp = self.client.beta.messages.create(betas=[_FALLBACK_BETA], fallbacks="default", **kwargs)
            else:
                resp = self.client.messages.create(**kwargs)
        except anthropic.AuthenticationError as err:
            raise ProviderError("Anthropic rejected the API key. Check GAT_ANTHROPIC_API_KEY in your .env file.") from err
        except anthropic.RateLimitError as err:
            raise ProviderError("Anthropic rate limit: still too many requests after retrying. Try again later.") from err
        except anthropic.APIStatusError as err:
            raise ProviderError(f"Anthropic answered {err.status_code}: {_short(str(err.message))}") from err
        except anthropic.APIConnectionError as err:
            raise ProviderError("Could not reach Anthropic (network problem).") from err

        # Step 3: a refusal has no usable text; fail the task so a person sees it.
        if resp.stop_reason == "refusal":
            raise ProviderError(f"Claude declined this request ({request.model}).")

        # Step 4: join the text parts of the reply and read the token counts.
        text = "".join(block.text for block in resp.content if block.type == "text")
        return ModelResponse(
            text=text,
            model=resp.model or request.model,
            provider=self.name,
            input_tokens=int(resp.usage.input_tokens or 0),
            output_tokens=int(resp.usage.output_tokens or 0),
            data=parse_json_reply(text) if request.json_output else None,
        )


# Read a company's API key from the settings.
def api_key_for(settings: Settings, preset: Preset) -> str | None:
    """The API key for a provider, read from settings (None if it needs none or none is set)."""
    # This company needs no key (e.g. Ollama).
    if not preset.key_setting:
        return None
    # Read the setting named on the fact card (e.g. groq_api_key).
    secret = getattr(settings, preset.key_setting, None)
    # Unwrap the hidden value ("" if not set).
    value = secret.get_secret_value() if secret is not None else ""
    # Empty means "no key".
    return value or None
