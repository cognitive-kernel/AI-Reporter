"""Construction of configured Ollama providers and optional failover endpoints."""
from app.llm import FallbackLLMProvider, RetryingLLMProvider
from app.ollama import OllamaClient


def build_ollama_provider(
    primary_url: str,
    fallback_url: str = "",
    timeout_seconds: int = 120,
    context_size: int = 8192,
    retry_attempts: int = 2,
):
    """Build local-first Ollama inference with optional transient-failure failover."""
    providers = [OllamaClient(primary_url, timeout_seconds, context_size)]
    if str(fallback_url or "").strip():
        providers.append(OllamaClient(fallback_url, timeout_seconds, context_size))
    return RetryingLLMProvider(
        FallbackLLMProvider(providers),
        max_attempts=retry_attempts,
    )
