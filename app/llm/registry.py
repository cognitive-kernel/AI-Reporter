"""Provider registry and bounded retry policy shared by all LLM backends."""
import time
from typing import Any

from app.llm.provider import LLMProvider, LLMProviderError


class LLMProviderRegistry:
    def __init__(self):
        self._providers: dict[str, LLMProvider] = {}

    def register(self, name: str, provider: LLMProvider) -> None:
        key = str(name or "").strip().casefold()
        if not key:
            raise ValueError("provider name is required")
        self._providers[key] = provider

    def get(self, name: str) -> LLMProvider:
        key = str(name or "").strip().casefold()
        try:
            return self._providers[key]
        except KeyError as exc:
            raise LookupError(f"LLM provider is not registered: {key}") from exc


class RetryingLLMProvider:
    """Retry only explicitly transient, provider-classified inference failures."""

    def __init__(self, provider: LLMProvider, max_attempts: int = 2, backoff_seconds: float = 0.4):
        self.provider = provider
        self.max_attempts = max(1, min(int(max_attempts), 3))
        self.backoff_seconds = max(0.0, min(float(backoff_seconds), 5.0))

    @property
    def base_url(self):
        return self.provider.base_url

    @property
    def timeout(self):
        return self.provider.timeout

    @property
    def context_size(self):
        return self.provider.context_size

    def _call(self, method: str, *args: Any, **kwargs: Any):
        for attempt in range(self.max_attempts):
            try:
                return getattr(self.provider, method)(*args, **kwargs)
            except LLMProviderError as exc:
                if not getattr(exc, "retryable", False) or attempt + 1 >= self.max_attempts:
                    raise
                time.sleep(self.backoff_seconds * (attempt + 1))

    def health(self):
        return self.provider.health()

    def model_info(self, name):
        return self._call("model_info", name)

    def generate(self, model, prompt, system=None, max_output_tokens=1024):
        return self._call(
            "generate", model, prompt, system=system,
            max_output_tokens=max_output_tokens,
        )

    def embed(self, model, inputs):
        return self._call("embed", model, inputs)

    def chat(self, model, messages, response_format=None, max_output_tokens=1024):
        return self._call(
            "chat", model, messages, response_format=response_format,
            max_output_tokens=max_output_tokens,
        )

    def chat_with_metadata(self, model, messages, response_format=None, max_output_tokens=1024):
        return self._call(
            "chat_with_metadata", model, messages, response_format=response_format,
            max_output_tokens=max_output_tokens,
        )

class FallbackLLMProvider:
    """Try configured providers in order, falling back only on transient failures."""

    def __init__(self, providers: list[LLMProvider]):
        self.providers = tuple(providers)
        if not self.providers:
            raise ValueError("at least one LLM provider is required")
        self._active_index = 0

    @property
    def base_url(self):
        return self.providers[self._active_index].base_url

    @property
    def timeout(self):
        return self.providers[self._active_index].timeout

    @property
    def context_size(self):
        # The planner must fit every configured fallback, not just the primary.
        return min(int(provider.context_size) for provider in self.providers)

    def _call(self, method: str, *args: Any, **kwargs: Any):
        last_error = None
        order = list(range(self._active_index, len(self.providers))) + list(
            range(0, self._active_index)
        )
        for index in order:
            try:
                result = getattr(self.providers[index], method)(*args, **kwargs)
                self._active_index = index
                return result
            except LLMProviderError as exc:
                if not getattr(exc, "retryable", False):
                    raise
                last_error = exc
        if last_error is not None:
            raise last_error
        raise RuntimeError("no LLM provider could handle the request")

    def health(self):
        statuses = []
        first_available = None
        for index, provider in enumerate(self.providers):
            try:
                status = provider.health()
            except Exception:
                status = {"available": False, "models": []}
            statuses.append(status)
            if status.get("available") and status.get("models"):
                self._active_index = index
                return {**status, "fallback_provider_active": index > 0}
            if status.get("available") and first_available is None:
                first_available = (index, status)
        if first_available is not None:
            self._active_index = first_available[0]
            return {**first_available[1], "fallback_provider_active": first_available[0] > 0}
        self._active_index = 0
        return {
            "available": False,
            "models": [],
            "provider_statuses": [
                {"available": bool(item.get("available"))} for item in statuses
            ],
        }

    def model_info(self, name):
        return self._call("model_info", name)

    def generate(self, model, prompt, system=None, max_output_tokens=1024):
        return self._call(
            "generate", model, prompt, system=system,
            max_output_tokens=max_output_tokens,
        )

    def embed(self, model, inputs):
        return self._call("embed", model, inputs)

    def chat(self, model, messages, response_format=None, max_output_tokens=1024):
        return self._call(
            "chat", model, messages, response_format=response_format,
            max_output_tokens=max_output_tokens,
        )

    def chat_with_metadata(self, model, messages, response_format=None, max_output_tokens=1024):
        return self._call(
            "chat_with_metadata", model, messages, response_format=response_format,
            max_output_tokens=max_output_tokens,
        )
