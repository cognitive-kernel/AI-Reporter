import pytest

from app.llm import LLMProviderError, LLMProviderRegistry, RetryingLLMProvider


class TemporaryFailure(LLMProviderError):
    retryable = True


class PermanentFailure(LLMProviderError):
    retryable = False


class FakeProvider:
    base_url = "http://127.0.0.1:11434"
    timeout = 5
    context_size = 4096

    def __init__(self, failures=0, error=TemporaryFailure):
        self.failures = failures
        self.error = error
        self.calls = 0

    def chat(self, *args, **kwargs):
        self.calls += 1
        if self.calls <= self.failures:
            raise self.error("provider failure")
        return "ok"

    def chat_with_metadata(self, *args, **kwargs):
        return {"content": self.chat(*args, **kwargs)}

    def generate(self, *args, **kwargs):
        return self.chat(*args, **kwargs)

    def embed(self, *args, **kwargs):
        return self.chat(*args, **kwargs)

    def model_info(self, *args, **kwargs):
        return self.chat(*args, **kwargs)

    def health(self):
        return {"available": True}


def test_provider_registry_is_case_insensitive():
    registry = LLMProviderRegistry()
    provider = FakeProvider()
    registry.register("Local-Ollama", provider)
    assert registry.get("LOCAL-OLLAMA") is provider


def test_retrying_provider_retries_only_transient_errors():
    provider = FakeProvider(failures=2)
    client = RetryingLLMProvider(provider, max_attempts=3, backoff_seconds=0)
    assert client.chat("model", [{"role": "user", "content": "hello"}]) == "ok"
    assert provider.calls == 3


def test_retrying_provider_does_not_retry_permanent_errors():
    provider = FakeProvider(failures=2, error=PermanentFailure)
    client = RetryingLLMProvider(provider, max_attempts=3, backoff_seconds=0)
    with pytest.raises(PermanentFailure):
        client.chat("model", [{"role": "user", "content": "hello"}])
    assert provider.calls == 1

def test_fallback_provider_uses_secondary_only_for_transient_failures():
    from app.llm import FallbackLLMProvider

    primary = FakeProvider(failures=1)
    secondary = FakeProvider()
    provider = FallbackLLMProvider([primary, secondary])

    assert provider.chat("model", [{"role": "user", "content": "hello"}]) == "ok"
    assert primary.calls == 1
    assert secondary.calls == 1


def test_fallback_provider_does_not_mask_permanent_failures():
    from app.llm import FallbackLLMProvider

    primary = FakeProvider(failures=1, error=PermanentFailure)
    secondary = FakeProvider()
    provider = FallbackLLMProvider([primary, secondary])

    with pytest.raises(PermanentFailure):
        provider.chat("model", [{"role": "user", "content": "hello"}])
    assert secondary.calls == 0

def test_fallback_provider_prefers_healthy_endpoint_with_installed_models():
    from app.llm import FallbackLLMProvider

    primary = FakeProvider()
    primary.health = lambda: {"available": True, "models": []}
    secondary = FakeProvider()
    secondary.health = lambda: {"available": True, "models": [{"name": "local-model"}]}
    secondary.context_size = 4096
    primary.context_size = 8192
    provider = FallbackLLMProvider([primary, secondary])

    health = provider.health()
    assert health["fallback_provider_active"] is True
    assert health["models"] == [{"name": "local-model"}]
    assert provider.context_size == 4096
    assert provider.chat("local-model", [{"role": "user", "content": "hello"}]) == "ok"
    assert secondary.calls == 1

def test_remote_fallback_disables_local_only_sensitive_value_hints():
    from app.llm import FallbackLLMProvider, RetryingLLMProvider
    from app.services.discovery_support import DiscoverySupport

    local = FakeProvider()
    remote = FakeProvider()
    remote.base_url = "https://llm.example.invalid"
    wrapped = RetryingLLMProvider(FallbackLLMProvider([local, remote]))

    assert DiscoverySupport._ollama_endpoint_is_loopback(wrapped) is False

def test_provider_adapters_expose_text_generation():
    from app.llm import FallbackLLMProvider, RetryingLLMProvider

    primary = FakeProvider()
    fallback = FallbackLLMProvider([primary])
    retrying = RetryingLLMProvider(fallback, max_attempts=1)

    assert retrying.generate("model", "prompt", system="system") == "ok"
    assert primary.calls == 1

def test_ollama_provider_factory_builds_local_primary_and_optional_fallback():
    from app.llm.factory import build_ollama_provider

    provider = build_ollama_provider(
        "http://127.0.0.1:11434",
        "http://127.0.0.1:11435",
        timeout_seconds=30,
        context_size=4096,
        retry_attempts=3,
    )
    assert isinstance(provider, RetryingLLMProvider)
    assert len(provider.provider.providers) == 2
    assert provider.context_size == 4096
    assert provider.max_attempts == 3
