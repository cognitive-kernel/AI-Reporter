from urllib.parse import urlparse
import math
import re

import httpx

from app.llm import LLMProviderError


class OllamaError(LLMProviderError):
    def __init__(self, message, retryable=False):
        super().__init__(message)
        self.retryable = bool(retryable)


class OllamaClient:
    """Standalone Ollama HTTP client; independent from other repositories."""
    def __init__(self, base_url="http://127.0.0.1:11434", timeout=120, context_size=8192):
        parsed = urlparse(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username:
            raise ValueError("OLLAMA_BASE_URL must be an absolute HTTP(S) URL without credentials")
        if isinstance(context_size, bool) or not isinstance(context_size, int) or not 2048 <= context_size <= 131072:
            raise ValueError("context_size must be between 2048 and 131072")
        self.base_url, self.timeout = base_url.rstrip("/"), timeout
        self.context_size = context_size

    @staticmethod
    def _is_retryable_http_error(exc):
        if isinstance(exc, httpx.HTTPStatusError):
            return exc.response.status_code in {408, 425, 429} or exc.response.status_code >= 500
        return isinstance(
            exc, (httpx.ConnectError, httpx.TimeoutException, httpx.RemoteProtocolError)
        )

    @staticmethod
    def _http_error_message(operation, exc):
        if isinstance(exc, httpx.HTTPStatusError):
            return f"{operation} failed: HTTP {exc.response.status_code}"
        if isinstance(exc, httpx.ReadTimeout):
            return f"{operation} failed: model response exceeded the configured read timeout"
        return f"{operation} failed: {type(exc).__name__}"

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
            raise OllamaError(
                self._http_error_message("Model inspection", exc),
                retryable=self._is_retryable_http_error(exc),
            ) from exc
        if not isinstance(result, dict):
            raise OllamaError("Invalid Ollama model metadata")
        return result

    def generate(self, model, prompt, system=None, max_output_tokens=1024):
        """Generate text through Ollama's provider-neutral completion endpoint."""
        if not isinstance(model, str) or not model.strip():
            raise ValueError("A generation model is required")
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 200000:
            raise ValueError("Generation prompt must contain 1 to 200000 characters")
        if system is not None and (not isinstance(system, str) or len(system) > 20000):
            raise ValueError("Generation system prompt is invalid")
        if (
            isinstance(max_output_tokens, bool)
            or not isinstance(max_output_tokens, int)
            or max_output_tokens < 1
        ):
            raise ValueError("max_output_tokens must be a positive integer")
        payload = {
            "model": model.strip(),
            "prompt": prompt,
            "stream": False,
            "options": {
                "temperature": 0,
                "num_ctx": self.context_size,
                "num_predict": max(64, min(max_output_tokens, 2048)),
            },
        }
        if system:
            payload["system"] = system
        try:
            response = httpx.post(
                self.base_url + "/api/generate",
                json=payload,
                timeout=httpx.Timeout(connect=10.0, read=self.timeout, write=30.0, pool=10.0),
            )
            response.raise_for_status()
            result = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise OllamaError(
                self._http_error_message("Ollama generation", exc),
                retryable=self._is_retryable_http_error(exc),
            ) from exc
        text = result.get("response") if isinstance(result, dict) else None
        if not isinstance(text, str) or not text.strip():
            raise OllamaError("Ollama returned an empty generation")
        return text.strip()

    def embed(self, model, inputs):
        """Return validated Ollama embeddings; callers decide persistence and cache scope."""
        if not isinstance(model, str) or not model.strip():
            raise ValueError("An embedding model is required")
        texts = [inputs] if isinstance(inputs, str) else inputs
        if not isinstance(texts, list) or not texts or len(texts) > 128:
            raise ValueError("Embedding input must contain 1 to 128 texts")
        if any(not isinstance(item, str) or not item.strip() or len(item) > 8192
               for item in texts):
            raise ValueError("Each embedding input must contain 1 to 8192 non-empty characters")
        try:
            response = httpx.post(
                self.base_url + "/api/embed",
                json={"model": model.strip(), "input": texts},
                timeout=httpx.Timeout(
                    connect=10.0, read=self.timeout, write=30.0, pool=10.0
                ),
            )
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise OllamaError(
                self._http_error_message("Ollama embedding", exc),
                retryable=self._is_retryable_http_error(exc),
            ) from exc

        vectors = payload.get("embeddings") if isinstance(payload, dict) else None
        if not isinstance(vectors, list) or len(vectors) != len(texts):
            raise OllamaError("Ollama returned an invalid embedding count")
        normalized = []
        dimensions = None
        for vector in vectors:
            if not isinstance(vector, list) or not vector:
                raise OllamaError("Ollama returned an empty embedding vector")
            if dimensions is None:
                dimensions = len(vector)
            if len(vector) != dimensions:
                raise OllamaError("Ollama returned inconsistent embedding dimensions")
            values = []
            for value in vector:
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise OllamaError("Ollama returned a non-numeric embedding value")
                number = float(value)
                if not math.isfinite(number):
                    raise OllamaError("Ollama returned a non-finite embedding value")
                values.append(number)
            normalized.append(values)
        return normalized

    def chat(self, model, messages, response_format=None, max_output_tokens=1024):
        """Return response text while preserving the established public API."""
        return self.chat_with_metadata(
            model, messages, response_format=response_format,
            max_output_tokens=max_output_tokens,
        )["content"]

    def chat_with_metadata(self, model, messages, response_format=None, max_output_tokens=1024):
        """Return response text and safe Ollama completion metadata.

        done_reason distinguishes malformed model output from output cut off
        by the generation-token limit.
        """
        if not isinstance(model, str) or not model.strip() or not messages:
            raise ValueError("A model and at least one message are required")
        if isinstance(max_output_tokens, bool) or not isinstance(max_output_tokens, int):
            raise ValueError("max_output_tokens must be an integer")
        max_output_tokens = max(64, min(max_output_tokens, 2048))
        is_qwen3 = model.casefold().startswith("qwen3")
        try:
            payload = {
                "model": model,
                "messages": messages,
                "stream": False,
                "options": {
                    "temperature": 0,
                    "num_ctx": self.context_size,
                    "num_predict": max_output_tokens,
                },
            }
            if is_qwen3:
                payload["think"] = False
            if response_format:
                payload["format"] = response_format
            response = httpx.post(
                self.base_url + "/api/chat",
                json=payload,
                timeout=httpx.Timeout(
                    connect=10.0, read=self.timeout, write=30.0, pool=10.0
                ),
            )
            response.raise_for_status()
            result = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise OllamaError(
                self._http_error_message("Ollama inference", exc),
                retryable=self._is_retryable_http_error(exc),
            ) from exc
        message = result.get("message") if isinstance(result, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise OllamaError("Ollama returned an empty response")
        content = re.sub(r"<think>.*?</think>", "", content, flags=re.IGNORECASE | re.DOTALL)
        return {
            "content": content.strip(),
            "done_reason": result.get("done_reason") if isinstance(result, dict) else None,
            "prompt_eval_count": result.get("prompt_eval_count") if isinstance(result, dict) else None,
            "eval_count": result.get("eval_count") if isinstance(result, dict) else None,
        }
