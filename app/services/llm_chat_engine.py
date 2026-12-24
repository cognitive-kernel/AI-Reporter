"""Name-blind LLM invocation and opaque catalog response restoration."""
import json
import re
import time

from app.observability import observe_context_budget_rejection, observe_llm_call
from app.services.errors import AssistantError


class LLMChatEngine:
    @staticmethod
    def _parse_json_object(raw):
        text = raw.strip()
        text = re.sub(r"<think>.*?</think>", "", text, flags=re.IGNORECASE | re.DOTALL).strip()
        if text.startswith("```"):
            text = text.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
        start = text.find("{")
        if start < 0:
            raise AssistantError("Model did not return a JSON object")
        try:
            value, _ = json.JSONDecoder().raw_decode(text[start:])
        except json.JSONDecodeError as exc:
            raise AssistantError("Model did not return valid JSON") from exc
        if not isinstance(value, dict):
            raise AssistantError("Model response has an invalid structure")
        return value

    @classmethod
    def _parse(cls, raw):
        value = cls._parse_json_object(raw)
        # Keep only the SQL planner contract; question-planner output uses the
        # generic JSON parser so its action fields are not discarded.
        allowed_keys = {
            "sql", "explanation", "chart", "parameters", "semantic_dictionary",
            "business_rule_ids", "post_query_calculations",
        }
        payload = {key: item for key, item in value.items() if key in allowed_keys}
        if not payload:
            raise AssistantError("Model response has an invalid structure")
        return payload

    def _chat_name_blind(self, opaque_catalog, question, model, messages, **kwargs):
        """Remove catalog identifiers from every model-bound message."""
        safe_messages = []
        for message in messages:
            copied = dict(message)
            # Static system instructions contain no catalog data. Every
            # model-bound user/context message is sanitized, including nested
            # dictionary keys and the user's question if it names a real object.
            if copied.get("role") != "system":
                # Keep the Ollama message envelope keys intact even if a real
                # catalog object happens to be named "role" or "content".
                copied["content"] = opaque_catalog.anonymize(copied.get("content"))
                for key in list(copied):
                    if key in {"role", "content"}:
                        continue
                    safe_key = opaque_catalog.anonymize(key) if isinstance(key, str) else key
                    safe_value = opaque_catalog.anonymize(copied[key])
                    if safe_key != key:
                        del copied[key]
                    copied[safe_key] = safe_value
            safe_messages.append(copied)
        serialized = json.dumps(safe_messages, ensure_ascii=False, default=str)
        estimated_tokens = max(1, (len(serialized) // 3), (len(serialized.encode("utf-8")) + 1) // 2)
        provider_context = max(2048, int(getattr(self.ollama, "context_size", 8192)))
        output_budget = min(
            max(64, int(kwargs.get("max_output_tokens", 1024))),
            max(64, provider_context // 4),
        )
        prompt_budget = int(getattr(self, "prompt_budget_tokens", 6144))
        input_budget = min(prompt_budget, provider_context - output_budget - 256)
        if estimated_tokens > input_budget:
            # Give unusually large evidence prompts more of the model context
            # while retaining at least 256 output tokens and the safety reserve.
            available_output = provider_context - estimated_tokens - 256
            if available_output >= 256:
                output_budget = min(output_budget, available_output)
                input_budget = min(
                    prompt_budget, provider_context - output_budget - 256,
                )
        kwargs["max_output_tokens"] = output_budget
        if estimated_tokens > input_budget:
            observe_context_budget_rejection()
            raise AssistantError(
                f"prompt_context_budget_exceeded: estimated={estimated_tokens}, allowed={input_budget}"
            )
        started = time.monotonic()
        failed = False
        try:
            return self.ollama.chat(model, safe_messages, **kwargs)
        except Exception:
            failed = True
            raise
        finally:
            observe_llm_call((time.monotonic() - started) * 1000, estimated_tokens, failed)

    @classmethod
    def _restore_opaque_text(cls, value, opaque_catalog):
        if isinstance(value, dict):
            return {
                key: cls._restore_opaque_text(item, opaque_catalog)
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [
                cls._restore_opaque_text(item, opaque_catalog)
                for item in value
            ]
        if isinstance(value, str):
            return opaque_catalog.restore_text(value)
        return value

    @classmethod
    def _restore_opaque_payload(cls, payload, opaque_catalog):
        for key in ("explanation", "semantic_dictionary", "chart", "post_query_calculations"):
            if key in payload:
                payload[key] = cls._restore_opaque_text(
                    payload[key], opaque_catalog
                )
        return payload



