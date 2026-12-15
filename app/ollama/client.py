from urllib.parse import urlparse

import httpx


class OllamaError(RuntimeError):
    pass


class OllamaClient:
    """Standalone Ollama HTTP client; independent from other repositories."""
    def __init__(self, base_url="http://127.0.0.1:11434", timeout=120):
        parsed = urlparse(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username:
            raise ValueError("OLLAMA_BASE_URL must be an absolute HTTP(S) URL without credentials")
        self.base_url, self.timeout = base_url.rstrip("/"), timeout

    def health(self):
        try:
            response = httpx.get(self.base_url + "/api/tags", timeout=min(self.timeout, 10))
            response.raise_for_status()
            payload = response.json()
            models = payload.get("models", []) if isinstance(payload, dict) else []
            return {"available": True, "models": models if isinstance(models, list) else []}
        except (httpx.HTTPError, ValueError) as exc:
            return {"available": False, "models": [], "error": type(exc).__name__}

    def model_info(self, name):
        if not name.strip():
            raise ValueError("Model name is required")
        try:
            response = httpx.post(self.base_url + "/api/show", json={"model": name}, timeout=20)
            response.raise_for_status()
            result = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise OllamaError(f"Model inspection failed: {type(exc).__name__}") from exc
        if not isinstance(result, dict):
            raise OllamaError("Invalid Ollama model metadata")
        return result

    def chat(self, model, messages, response_format=None):
        if not model.strip() or not messages:
            raise ValueError("A model and at least one message are required")
        try:
            response = httpx.post(self.base_url + "/api/chat",
                json={**{"model": model, "messages": messages, "stream": False}, **({"format": response_format} if response_format else {})}, timeout=self.timeout)
            response.raise_for_status()
            result = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise OllamaError(f"Ollama inference failed: {type(exc).__name__}") from exc
        content = result.get("message", {}).get("content") if isinstance(result, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise OllamaError("Ollama returned an empty response")
        return content.strip()
