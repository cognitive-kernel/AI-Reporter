function toFiniteNumber(value) {
  if (value === null || value === undefined || (typeof value === "string" && value.trim() === "")) {
    return Number.NaN;
  }
  return Number(value);
}

export function prepareChartData(spec, rows) {
  if (!spec || !Array.isArray(rows) || rows.length === 0) {
    return { valid: false, reason: "no_data" };
  }

  const values = rows.map((row) => toFiniteNumber(row?.[spec.y_key]));
  if (values.some((value) => !Number.isFinite(value))) {
    return { valid: false, reason: "invalid_numeric_value" };
  }

  const labels = rows.map((row) => String(row?.[spec.x_key] ?? ""));
  if (spec.type === "pie" || spec.type === "doughnut") {
    if (values.some((value) => value < 0)) {
      return { valid: false, reason: "negative_pie_value" };
    }
    const total = values.reduce((sum, value) => sum + value, 0);
    if (!Number.isFinite(total) || total <= 0) {
      return { valid: false, reason: "non_positive_pie_total" };
    }
  }

  let xValues = null;
  if (spec.type === "scatter") {
    xValues = rows.map((row) => toFiniteNumber(row?.[spec.x_key]));
    if (xValues.some((value) => !Number.isFinite(value))) {
      return { valid: false, reason: "invalid_scatter_x_value" };
    }
  }

  return { valid: true, values, labels, xValues };
}
