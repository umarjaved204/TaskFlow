import { expect, test } from 'vitest'
import { axisStep, axisTimeStep, duration, failureRate, formatTimeIn, seconds } from './format'

test.each([
  [-40, '0 ms'],
  [849.6, '850 ms'],
  [4260, '4.2 s'],
  [59_990, '59.9 s'],
  [185_000, '3 min 5 s'],
  [300_000, '5 min'],
  [7_500_000, '2 h 5 min'],
  [273_600_000, '3 d 4 h'],
])('%d ms is %s', (ms, text) => {
  expect(duration(ms)).toBe(text)
})

test('a time is shown in a given timezone, if the browser knows it', () => {
  expect(formatTimeIn('2026-01-01T08:30:00Z', 'Europe/Berlin')).toContain('9:30:00')
  expect(formatTimeIn('2026-01-01T08:30:00Z', 'Factory')).toBeNull()
})

test.each([
  [0, 0, '–'],
  [5, 0, '0%'],
  [3, 1, '25%'],
  [0, 2, '100%'],
  [2, 1, '33.3%'],
  [99_999, 1, '<0.1%'],
])('%d completed and %d failed attempts have a failure rate of %s', (completed, failed, text) => {
  expect(failureRate({ completed, failed })).toBe(text)
})

test('a missing time is not shown as zero', () => {
  expect([seconds(null), seconds(0), seconds(1.5)]).toEqual(['–', '0 ms', '1.5 s'])
})

test.each([
  [0, 1],
  [1, 0.2],
  [5, 1],
  [7, 2],
  [24, 5],
  [51, 20],
  [1000, 200],
])('an axis up to %d has steps of %d', (max, step) => {
  expect(axisStep(max)).toBeCloseTo(step)
})

test.each([
  [90, 20],
  [600, 120],
  [130, 60],
  [36_000, 7200],
])('a time axis up to %d s has steps of %d s', (max, step) => {
  expect(axisTimeStep(max)).toBe(step)
})
