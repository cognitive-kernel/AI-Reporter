import assert from "node:assert/strict";
import test from "node:test";

import { buildModelOptions } from "../../app/static/js/model_options.mjs";


test("keeps saved model selected when Ollama is unavailable", () => {
  const result = buildModelOptions([], "qwen3:8b", null, false);

  assert.equal(result.selected, "qwen3:8b");
  assert.deepEqual(result.options, [{
    value: "qwen3:8b",
    label: "qwen3:8b (تنظیم ذخیره‌شده؛ Ollama در دسترس نیست)",
    disabled: false,
  }]);
});


test("retains a saved but uninstalled model alongside installed models", () => {
  const result = buildModelOptions(
    [{ name: "llama3:8b" }],
    "qwen3:8b",
    "llama3:8b",
    true,
  );

  assert.equal(result.selected, "llama3:8b");
  assert.deepEqual(result.options, [
    { value: "qwen3:8b", label: "qwen3:8b (در Ollama نصب نیست)", disabled: true },
    { value: "llama3:8b", label: "llama3:8b", disabled: false },
  ]);
});


test("uses the saved model when it is installed", () => {
  const result = buildModelOptions(
    [{ name: "llama3:8b" }, { name: "qwen3:8b" }],
    "qwen3:8b",
    "llama3:8b",
    true,
  );

  assert.equal(result.selected, "llama3:8b");
});


test("shows an empty state when neither a saved nor installed model exists", () => {
  const result = buildModelOptions([], "", null, false);

  assert.equal(result.selected, "");
  assert.equal(result.options[0].value, "");
});
