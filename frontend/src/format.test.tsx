import { expect, test } from 'vitest'
import { duration } from './format'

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
