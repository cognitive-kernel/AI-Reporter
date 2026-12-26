"""Provider-neutral contract consumed by the assistant pipeline."""
from typing import Any, Protocol, runtime_checkable


class LLMProviderError(RuntimeError):
    """Base error for provider-neutral inference failures."""

    retryable = False


@runtime_checkable
class LLMProvider(Protocol):
    base_url: str
    timeout: int
    context_size: int

    def health(self) -> dict[str, Any]: ...

    def model_info(self, name: str) -> dict[str, Any]: ...

    def generate(
        self, model: str, prompt: str, system: str | None = None,
        max_output_tokens: int = 1024,
    ) -> str: ...

    def embed(self, model: str, inputs: str | list[str]) -> list[list[float]]: ...

    def chat(
        self, model: str, messages: list[dict[str, Any]],
        response_format: str | dict[str, Any] | None = None,
        max_output_tokens: int = 1024,
    ) -> str: ...

    def chat_with_metadata(
        self, model: str, messages: list[dict[str, Any]],
        response_format: str | dict[str, Any] | None = None,
        max_output_tokens: int = 1024,
    ) -> dict[str, Any]: ...
