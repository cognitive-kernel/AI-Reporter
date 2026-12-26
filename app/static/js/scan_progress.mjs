export function formatInferenceProgress(state) {
  if (!state || !Number(state.total_batches)) return "";
  const processed = Number(state.completed_batches) || 0;
  const total = Number(state.total_batches) || 0;
  const tables = Number(state.completed_tables) || 0;
  const totalTables = Number(state.total_tables) || 0;
  const successful = Number(state.successful_batches ?? state.successful_batch_count) || 0;
  const hypotheses = Number(state.hypothesis_count) || 0;
  const parts = [
    `بسته‌های پردازش‌شده: ${processed.toLocaleString('fa-IR')} از ${total.toLocaleString('fa-IR')}`,
    `موفق: ${successful.toLocaleString('fa-IR')}`,
    `جدول‌های پردازش‌شده: ${tables.toLocaleString('fa-IR')} از ${totalTables.toLocaleString('fa-IR')}`,
    `فرضیه‌ها: ${hypotheses.toLocaleString('fa-IR')}`,
  ];
  const remaining = Number(state.estimated_remaining_seconds);
  if (Number.isFinite(remaining) && remaining >= 0 && state.estimated_remaining_seconds != null) {
    const seconds = Math.ceil(remaining);
    const duration = seconds < 60
      ? `${seconds.toLocaleString('fa-IR')} ثانیه`
      : seconds < 3600
        ? `${Math.ceil(seconds / 60).toLocaleString('fa-IR')} دقیقه`
        : `${Math.floor(seconds / 3600).toLocaleString('fa-IR')} ساعت و ${Math.ceil((seconds % 3600) / 60).toLocaleString('fa-IR')} دقیقه`;
    parts.push(`زمان تقریبی باقی‌مانده: ${duration}`);
  }
  return parts.join(' | ');
}
