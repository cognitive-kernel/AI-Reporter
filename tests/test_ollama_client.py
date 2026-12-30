import httpx
import pytest

from app.ollama import OllamaClient, OllamaError


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


def test_health_returns_installed_models(monkeypatch):
    monkeypatch.setattr(httpx, "get", lambda *args, **kwargs: FakeResponse({
        "models": [{"name": "qwen-local"}]
    }))
    result = OllamaClient().health()
    assert result["available"] is True
    assert result["models"][0]["name"] == "qwen-local"


def test_health_reports_unavailable_service(monkeypatch):
    def fail(*args, **kwargs):
        raise httpx.HTTPError("offline")
    monkeypatch.setattr(httpx, "get", fail)
    result = OllamaClient().health()
    assert result["available"] is False
    assert result["models"] == []


def test_chat_uses_deterministic_options_and_strips_reasoning(monkeypatch):
    captured = {}

    def fake_post(*args, **kwargs):
        captured.update(kwargs["json"])
        return FakeResponse({"message": {"content": '<think>internal reasoning</think>{"ok":true}'}})

    monkeypatch.setattr(httpx, "post", fake_post)
    result = OllamaClient().chat(
        "qwen3:8b", [{"role": "user", "content": "سلام"}], response_format="json"
    )

    assert result == '{"ok":true}'
    assert captured["options"] == {"temperature": 0, "num_ctx": 8192, "num_predict": 1024}
    assert captured["think"] is False
    assert captured["model"] == "qwen3:8b"
    assert captured["format"] == "json"


def test_chat_with_metadata_exposes_completion_reason_and_token_counts(monkeypatch):
    monkeypatch.setattr(httpx, "post", lambda *args, **kwargs: FakeResponse({
        "message": {"content": '{"hypotheses": []}'},
        "done_reason": "length",
        "prompt_eval_count": 1200,
        "eval_count": 1024,
    }))

    result = OllamaClient().chat_with_metadata(
        "qwen3:8b", [{"role": "user", "content": "infer"}],
        response_format={"type": "object"}, max_output_tokens=1024,
    )

    assert result == {
        "content": '{"hypotheses": []}',
        "done_reason": "length",
        "prompt_eval_count": 1200,
        "eval_count": 1024,
    }


def test_chat_rejects_empty_response(monkeypatch):
    monkeypatch.setattr(httpx, "post", lambda *args, **kwargs: FakeResponse({
        "message": {"content": " "}
    }))
    with pytest.raises(OllamaError):
        OllamaClient().chat("local-model", [{"role": "user", "content": "hello"}])


def test_qwen3_thinking_only_response_preserves_metadata_for_retry(monkeypatch):
    monkeypatch.setattr(httpx, "post", lambda *args, **kwargs: FakeResponse({
        "message": {"content": "", "thinking": "private reasoning"},
        "done_reason": "length",
        "prompt_eval_count": 7000,
        "eval_count": 3072,
    }))

    result = OllamaClient().chat_with_metadata(
        "qwen3:8b", [{"role": "user", "content": "analyze"}],
        max_output_tokens=3072, think=True,
    )

    assert result == {
        "content": "",
        "done_reason": "length",
        "prompt_eval_count": 7000,
        "eval_count": 3072,
    }


def test_chat_includes_http_status_and_ollama_error_body(monkeypatch):
    request = httpx.Request("POST", "http://127.0.0.1:11434/api/chat")
    response = httpx.Response(400, request=request, text='{"error":"context length exceeded"}')

    def fail(*args, **kwargs):
        raise httpx.HTTPStatusError("Bad Request", request=request, response=response)

    monkeypatch.setattr(httpx, "post", fail)
    with pytest.raises(OllamaError, match=r"HTTP 400.*context length exceeded"):
        OllamaClient().chat("local-model", [{"role": "user", "content": "hello"}])


def test_rejects_url_with_embedded_credentials():
    with pytest.raises(ValueError):
        OllamaClient("http://user:password@localhost:11434")


def test_qwen3_chat_bounds_generation_and_disables_thinking(monkeypatch):
    captured = {}
    monkeypatch.setattr(httpx, "post", lambda *args, **kwargs: (
        captured.update(kwargs["json"]) or FakeResponse({
            "message": {"content": '{"ok":true}'}
        })
    ))
    OllamaClient().chat(
        "qwen3:8b", [{"role": "user", "content": "report"}],
        response_format="json", max_output_tokens=512,
    )
    assert captured["think"] is False
    assert captured["options"]["num_predict"] == 512
    assert captured["options"]["num_ctx"] == 8192


def test_chat_uses_configured_temperature_context_and_output_cap(monkeypatch):
    captured = {}
    monkeypatch.setattr(httpx, "post", lambda *args, **kwargs: (
        captured.update(kwargs["json"]) or FakeResponse({
            "message": {"content": "ok"}
        })
    ))
    client = OllamaClient(
        temperature=0.4, num_ctx=16384, max_output_tokens=4096,
    )
    client.chat(
        "qwen3:8b", [{"role": "user", "content": "analyze"}],
        max_output_tokens=8192,
    )
    assert captured["options"] == {
        "temperature": 0.4, "num_ctx": 16384, "num_predict": 4096,
    }


def test_non_qwen3_chat_does_not_send_think_flag(monkeypatch):
    captured = {}
    monkeypatch.setattr(httpx, "post", lambda *args, **kwargs: (
        captured.update(kwargs["json"]) or FakeResponse({
            "message": {"content": "ok"}
        })
    ))
    OllamaClient().chat("gemma4:12b", [{"role": "user", "content": "hello"}])
    assert "think" not in captured


def test_chat_rejects_invalid_generation_budget():
    with pytest.raises(ValueError):
        OllamaClient().chat(
            "local-model", [{"role": "user", "content": "hello"}],
            max_output_tokens=True,
        )


def test_chat_reports_read_timeout_as_model_response_timeout(monkeypatch):
    def fail(*args, **kwargs):
        raise httpx.ReadTimeout("no model output")
    monkeypatch.setattr(httpx, "post", fail)
    with pytest.raises(OllamaError, match="model response exceeded"):
        OllamaClient(timeout=600).chat(
            "qwen3:8b", [{"role": "user", "content": "report"}]
        )


def test_chat_clamps_unreasonably_large_output_budget_to_safe_limit(monkeypatch):
    captured = {}
    monkeypatch.setattr(httpx, "post", lambda *args, **kwargs: (
        captured.update(kwargs["json"]) or FakeResponse({
            "message": {"content": "ok"}
        })
    ))
    OllamaClient().chat(
        "local-model", [{"role": "user", "content": "hello"}],
        max_output_tokens=9000,
    )
    assert captured["options"]["num_predict"] == 8192


def test_embed_posts_batch_and_returns_finite_vectors(monkeypatch):
    captured = {}

    def fake_post(url, **kwargs):
        captured["url"] = url
        captured.update(kwargs["json"])
        return FakeResponse({"embeddings": [[0.1, 0.2], [0.3, 0.4]]})

    monkeypatch.setattr(httpx, "post", fake_post)
    result = OllamaClient().embed("nomic-embed-text", ["فروش", "sales"])

    assert captured["url"].endswith("/api/embed")
    assert captured["model"] == "nomic-embed-text"
    assert captured["input"] == ["فروش", "sales"]
    assert result == [[0.1, 0.2], [0.3, 0.4]]


def test_embed_accepts_single_text(monkeypatch):
    captured = {}
    monkeypatch.setattr(httpx, "post", lambda url, **kwargs: (
        captured.update(kwargs["json"]) or FakeResponse({"embeddings": [[1, 0, -1]]})
    ))

    assert OllamaClient().embed("embedding-model", "inventory") == [[1.0, 0.0, -1.0]]
    assert captured["input"] == ["inventory"]


@pytest.mark.parametrize("payload", [
    {},
    {"embeddings": []},
    {"embeddings": [[0.1], [0.2], [0.3]]},
    {"embeddings": [[]]},
    {"embeddings": [[0.1, "bad"]]},
    {"embeddings": [[float("nan")]]},
    {"embeddings": [[float("inf")]]},
    {"embeddings": [[True]]},
])
def test_embed_rejects_invalid_vectors(monkeypatch, payload):
    monkeypatch.setattr(httpx, "post", lambda *args, **kwargs: FakeResponse(payload))
    with pytest.raises(OllamaError):
        OllamaClient().embed("embedding-model", ["one", "two"] if len(
            payload.get("embeddings", [])
        ) == 2 else "one")


@pytest.mark.parametrize("model,inputs", [
    ("", "text"),
    ("model", ""),
    ("model", []),
    ("model", ["valid", ""]),
    ("model", ["x" * 8193]),
    ("model", ["x"] * 129),
    ("model", [None]),
])
def test_embed_rejects_invalid_inputs(model, inputs):
    with pytest.raises(ValueError):
        OllamaClient().embed(model, inputs)


def test_embed_includes_http_error_details(monkeypatch):
    request = httpx.Request("POST", "http://127.0.0.1:11434/api/embed")
    response = httpx.Response(404, request=request, text='{"error":"model not found"}')

    def fail(*args, **kwargs):
        raise httpx.HTTPStatusError("Not Found", request=request, response=response)

    monkeypatch.setattr(httpx, "post", fail)
    with pytest.raises(OllamaError, match=r"HTTP 404.*model not found"):
        OllamaClient().embed("missing-embedding-model", "text")



def test_chat_with_metadata_accepts_bounded_per_request_read_timeout(monkeypatch):
    captured = {}
    monkeypatch.setattr(httpx, "post", lambda *args, **kwargs: (
        captured.update(kwargs) or FakeResponse({
            "message": {"content": '{"ok":true}'}
        })
    ))

    OllamaClient(timeout=120).chat_with_metadata(
        "qwen3:8b", [{"role": "user", "content": "infer"}],
        timeout_seconds=300,
    )

    assert captured["timeout"].read == 300



def test_qwen3_chat_can_enable_reasoning_per_request(monkeypatch):
    captured = {}
    monkeypatch.setattr(httpx, "post", lambda *args, **kwargs: (
        captured.update(kwargs["json"]) or FakeResponse({
            "message": {"content": '{"ok":true}'}
        })
    ))
    OllamaClient().chat_with_metadata(
        "qwen3:8b", [{"role": "user", "content": "analyze evidence"}],
        think=True,
    )
    assert captured["think"] is True


def test_non_qwen3_chat_ignores_reasoning_flag(monkeypatch):
    captured = {}
    monkeypatch.setattr(httpx, "post", lambda *args, **kwargs: (
        captured.update(kwargs["json"]) or FakeResponse({
            "message": {"content": "ok"}
        })
    ))
    OllamaClient().chat_with_metadata(
        "gemma4:12b", [{"role": "user", "content": "analyze evidence"}],
        think=True,
    )
    assert "think" not in captured
