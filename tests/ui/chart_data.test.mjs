import test from "node:test";
import assert from "node:assert/strict";

import { prepareChartData } from "../../app/static/js/chart_data.mjs";

test("accepts positive pie chart values", () => {
  const result = prepareChartData(
    { type: "pie", x_key: "label", y_key: "value" },
    [{ label: "A", value: 2 }, { label: "B", value: 3 }],
  );

  assert.equal(result.valid, true);
  assert.deepEqual(result.values, [2, 3]);
  assert.deepEqual(result.labels, ["A", "B"]);
});

test("rejects a pie chart when all values are zero", () => {
  const result = prepareChartData(
    { type: "pie", x_key: "label", y_key: "value" },
    [{ label: "A", value: 0 }, { label: "B", value: 0 }],
  );

  assert.deepEqual(result, { valid: false, reason: "non_positive_pie_total" });
});

test("rejects negative pie chart values", () => {
  const result = prepareChartData(
    { type: "doughnut", x_key: "label", y_key: "value" },
    [{ label: "A", value: 4 }, { label: "B", value: -1 }],
  );

  assert.deepEqual(result, { valid: false, reason: "negative_pie_value" });
});

test("rejects non-finite numeric values", () => {
  const result = prepareChartData(
    { type: "bar", x_key: "label", y_key: "value" },
    [{ label: "A", value: "not-a-number" }],
  );

  assert.deepEqual(result, { valid: false, reason: "invalid_numeric_value" });
});

test("rejects non-finite scatter x values", () => {
  const result = prepareChartData(
    { type: "scatter", x_key: "x", y_key: "y" },
    [{ x: "unknown", y: 1 }],
  );

  assert.deepEqual(result, { valid: false, reason: "invalid_scatter_x_value" });
});

test("reports empty input without treating it as a rendering error", () => {
  assert.deepEqual(
    prepareChartData({ type: "bar", x_key: "label", y_key: "value" }, []),
    { valid: false, reason: "no_data" },
  );
});

test("rejects missing values instead of silently converting them to zero", () => {
  const result = prepareChartData(
    { type: "bar", x_key: "label", y_key: "value" },
    [{ label: "A", value: null }],
  );

  assert.deepEqual(result, { valid: false, reason: "invalid_numeric_value" });
});
