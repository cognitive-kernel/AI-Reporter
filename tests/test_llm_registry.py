from app.llm.model_selection import select_model_by_quality
from app.llm.registry import LLMProviderRegistry, RetryingLLMProvider
from app.llm.provider import LLMProviderError


def test_quality_selector_uses_measured_score_subject_to_ram():
    installed = [{"name": "small"}, {"name": "large"}]
    profiles = {
        "small": {"quality_score": 0.72, "required_ram_gb": 4},
        "large": {"quality_score": 0.94, "required_ram_gb": 12},
    }
    assert select_model_by_quality(installed, profiles, 8, "small") == "small"
    assert select_model_by_quality(installed, profiles, 16, "small") == "large"


def test_quality_selector_falls_back_when_no_measured_profile_is_feasible():
    assert select_model_by_quality([{"name": "base"}], {}, 8, "base") == "base"


def test_provider_registry_normalizes_names():
    registry = LLMProviderRegistry()
    provider = object()
    registry.register(" Ollama ", provider)
    assert registry.get("ollama") is provider


class TransientFailure(LLMProviderError):
    retryable = True


class FakeProvider:
    base_url = "http://localhost:11434"
    timeout = 10
    context_size = 4096

    def __init__(self):
        self.calls = 0

    def chat(self, *args, **kwargs):
        self.calls += 1
        if self.calls == 1:
            raise TransientFailure("temporary")
        return "ok"

    def embed(self, *args, **kwargs):
        return []

    def health(self):
        return {"available": True}

    def model_info(self, name):
        return {}

    def chat_with_metadata(self, *args, **kwargs):
        return {"content": "ok"}


def test_retry_wrapper_retries_only_transient_provider_failures():
    provider = FakeProvider()
    wrapped = RetryingLLMProvider(provider, max_attempts=2, backoff_seconds=0)
    assert wrapped.chat("m", [{"role": "user", "content": "hi"}]) == "ok"
    assert provider.calls == 2
