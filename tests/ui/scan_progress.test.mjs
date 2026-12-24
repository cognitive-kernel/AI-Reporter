import test from 'node:test';
import assert from 'node:assert/strict';
import { formatInferenceProgress } from '../../app/static/js/scan_progress.mjs';

test('formats inference progress with processed and successful batches separately', () => {
  const value = formatInferenceProgress({
    total_batches: 1278, completed_batches: 25, successful_batches: 23,
    completed_tables: 150, total_tables: 7664, hypothesis_count: 59,
  });
  assert.match(value, /۲۵ از ۱٬۲۷۸/);
  assert.match(value, /موفق: ۲۳/);
  assert.match(value, /۱۵۰ از ۷٬۶۶۴/);
});

test('formats estimated remaining time in hours and minutes', () => {
  const value = formatInferenceProgress({
    total_batches: 10, completed_batches: 2, successful_batches: 2,
    completed_tables: 12, total_tables: 60, hypothesis_count: 4,
    estimated_remaining_seconds: 3661,
  });
  assert.match(value, /زمان تقریبی باقی‌مانده: ۱ ساعت و ۲ دقیقه/);
});

test('omits unavailable ETA and empty inference state', () => {
  assert.equal(formatInferenceProgress({}), '');
  const value = formatInferenceProgress({ total_batches: 2, estimated_remaining_seconds: null });
  assert.doesNotMatch(value, /زمان تقریبی/);
});
