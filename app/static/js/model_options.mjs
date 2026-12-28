export function buildModelOptions(models, savedModel, selectedModel, ollamaAvailable) {
  const installed = Array.isArray(models)
    ? models.filter(item => item && typeof item.name === "string" && item.name).map(item => item.name)
    : [];
  const saved = typeof savedModel === "string" ? savedModel.trim() : "";
  const options = [];

  if (saved && !installed.includes(saved)) {
    options.push({
      value: saved,
      label: ollamaAvailable
        ? saved + " (در Ollama نصب نیست)"
        : saved + " (تنظیم ذخیره‌شده؛ Ollama در دسترس نیست)",
      disabled: Boolean(ollamaAvailable),
    });
  }

  for (const name of installed) {
    options.push({ value: name, label: name, disabled: false });
  }

  if (!options.length) {
    options.push({
      value: "",
      label: "هیچ مدلی در Ollama پیدا نشد",
      disabled: false,
    });
  }

  const preferred = [selectedModel, saved].find(
    value => typeof value === "string" && options.some(option => option.value === value),
  );
  return { options, selected: preferred || installed[0] || "" };
}
