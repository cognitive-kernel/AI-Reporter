import httpx

from app.ollama import OllamaClient


def _status_error(status_code: int):
    request = httpx.Request("POST", "http://ollama.local/api/chat")
    response = httpx.Response(status_code, request=request, text="sensitive prompt fragment")
    return httpx.HTTPStatusError("provider failure", request=request, response=response)


def test_ollama_retries_only_transient_http_statuses():
    assert OllamaClient._is_retryable_http_error(_status_error(429))
    assert OllamaClient._is_retryable_http_error(_status_error(503))
    assert not OllamaClient._is_retryable_http_error(_status_error(400))
    assert not OllamaClient._is_retryable_http_error(_status_error(401))


def test_ollama_error_message_does_not_expose_provider_response_body():
    error = _status_error(500)
    message = OllamaClient._http_error_message("Inference", error)
    assert "HTTP 500" in message
    assert "sensitive prompt fragment" not in message
