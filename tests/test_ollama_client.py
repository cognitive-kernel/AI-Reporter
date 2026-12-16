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
        return FakeResponse({"message": {"content": "<think>internal reasoning</think>{\\"ok\\":true}"}})

    monkeypatch.setattr(httpx, "post", fake_post)
    result = OllamaClient().chat(
        "qwen3:8b", [{"role": "user", "content": "سلام"}], response_format="json"
    )

    assert result == '{"ok":true}'
    assert captured["options"] == {"temperature": 0, "num_ctx": 32768}
    assert captured["model"] == "qwen3:8b"
    assert captured["format"] == "json"


def test_chat_rejects_empty_response(monkeypatch):
    monkeypatch.setattr(httpx, "post", lambda *args, **kwargs: FakeResponse({
        "message": {"content": " "}
    }))
    with pytest.raises(OllamaError):
        OllamaClient().chat("local-model", [{"role": "user", "content": "hello"}])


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
