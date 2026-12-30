from urllib.parse import urlparse
import math
import re

import httpx


class OllamaError(RuntimeError):
    pass


class OllamaClient:
    """Standalone Ollama HTTP client; independent from other repositories."""
    def __init__(
        self, base_url="http://127.0.0.1:11434", timeout=120,
        temperature=0.0, num_ctx=8192, max_output_tokens=8192,
        thinking_enabled=False,
    ):
        parsed = urlparse(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username:
            raise ValueError("OLLAMA_BASE_URL must be an absolute HTTP(S) URL without credentials")
        if isinstance(temperature, bool) or not isinstance(temperature, (int, float)) or not 0 <= float(temperature) <= 2:
            raise ValueError("temperature must be between 0 and 2")
        if isinstance(num_ctx, bool) or not isinstance(num_ctx, int) or not 2048 <= num_ctx <= 131072:
            raise ValueError("num_ctx must be between 2048 and 131072")
        if isinstance(max_output_tokens, bool) or not isinstance(max_output_tokens, int) or not 256 <= max_output_tokens <= 8192:
            raise ValueError("max_output_tokens must be between 256 and 8192")
        self.base_url, self.timeout = base_url.rstrip("/"), timeout
        self.temperature = float(temperature)
        self.num_ctx = num_ctx
        self.max_output_tokens = max_output_tokens
        self.thinking_enabled = bool(thinking_enabled)

    @staticmethod
    def _http_error_message(operation, exc):
        if isinstance(exc, httpx.HTTPStatusError):
            response = exc.response
            try:
                detail = response.text.strip()
            except Exception:
                detail = ""
            detail = detail[:1200] if detail else "No response body"
            return f"{operation} failed: HTTP {response.status_code}: {detail}"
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
            raise OllamaError(self._http_error_message("Model inspection", exc)) from exc
        if not isinstance(result, dict):
            raise OllamaError("Invalid Ollama model metadata")
        return result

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
            raise OllamaError(self._http_error_message("Ollama embedding", exc)) from exc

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

    def chat(
        self, model, messages, response_format=None, max_output_tokens=1024,
        timeout_seconds=None, think=None,
    ):
        """Return response text while preserving the established public API."""
        return self.chat_with_metadata(
            model, messages, response_format=response_format,
            max_output_tokens=max_output_tokens, timeout_seconds=timeout_seconds,
            think=think,
        )["content"]

    def chat_with_metadata(
        self, model, messages, response_format=None, max_output_tokens=1024,
        timeout_seconds=None, think=None,
    ):
        """Return response text and safe Ollama completion metadata.

        done_reason distinguishes malformed model output from output cut off
        by the generation-token limit.
        """
        if not isinstance(model, str) or not model.strip() or not messages:
            raise ValueError("A model and at least one message are required")
        if isinstance(max_output_tokens, bool) or not isinstance(max_output_tokens, int):
            raise ValueError("max_output_tokens must be an integer")
        max_output_tokens = max(64, min(max_output_tokens, self.max_output_tokens, 8192))
        is_qwen3 = model.casefold().startswith("qwen3")
        read_timeout = self.timeout if timeout_seconds is None else timeout_seconds
        if isinstance(read_timeout, bool) or not isinstance(read_timeout, (int, float)):
            raise ValueError("timeout_seconds must be numeric")
        read_timeout = max(5.0, min(float(read_timeout), 600.0))
        try:
            payload = {
                "model": model,
                "messages": messages,
                "stream": False,
                "options": {
                    "temperature": self.temperature,
                    "num_ctx": self.num_ctx,
                    "num_predict": max_output_tokens,
                },
            }
            if is_qwen3:
                payload["think"] = bool(think) if think is not None else False
            if response_format:
                payload["format"] = response_format
            response = httpx.post(
                self.base_url + "/api/chat",
                json=payload,
                timeout=httpx.Timeout(
                    connect=10.0, read=read_timeout, write=30.0, pool=10.0
                ),
            )
            response.raise_for_status()
            result = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise OllamaError(self._http_error_message("Ollama inference", exc)) from exc
        message = result.get("message") if isinstance(result, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        thinking = message.get("thinking") if isinstance(message, dict) else None
        done_reason = result.get("done_reason") if isinstance(result, dict) else None
        if not isinstance(content, str) or not content.strip():
            # Qwen3 can spend the entire generation budget in its separate
            # thinking field. Preserve completion metadata so scan inference
            # can retry with a larger budget; never expose the reasoning text.
            if not (isinstance(thinking, str) and thinking.strip()):
                raise OllamaError("Ollama returned an empty response")
            content = ""
        content = re.sub(r"<think>.*?</think>", "", content, flags=re.IGNORECASE | re.DOTALL)
        return {
            "content": content.strip(),
            "done_reason": done_reason,
            "prompt_eval_count": result.get("prompt_eval_count") if isinstance(result, dict) else None,
            "eval_count": result.get("eval_count") if isinstance(result, dict) else None,
        }
