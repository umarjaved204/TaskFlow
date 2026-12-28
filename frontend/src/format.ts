const parts = (large: number, unit: string, small: number, smallUnit: string) =>
  small ? `${large} ${unit} ${small} ${smallUnit}` : `${large} ${unit}`

/** "850 ms", "4.2 s", "3 min 5 s", "2 h 5 min", "3 d 4 h". */
export function duration(ms: number): string {
  // Two clocks can disagree by a little.
  if (ms < 1000) return `${Math.max(0, Math.round(ms))} ms`
  const seconds = Math.floor(ms / 1000)
  if (seconds < 60) return `${Math.floor(ms / 100) / 10} s`
  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) return parts(minutes, 'min', seconds % 60, 's')
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return parts(hours, 'h', minutes % 60, 'min')
  return parts(Math.floor(hours / 24), 'd', hours % 24, 'h')
}

export function between(start: string, end: string | number): string {
  return duration(new Date(end).getTime() - Date.parse(start))
}

const LOCAL = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'medium' })

export function formatTime(value: string): string {
  return LOCAL.format(new Date(value))
}

/** Null if the browser does not know the timezone. The server can know more of them. */
export function formatTimeIn(value: string, timeZone: string): string | null {
  try {
    return new Intl.DateTimeFormat(undefined, {
      dateStyle: 'medium',
      timeStyle: 'medium',
      timeZone,
    }).format(new Date(value))
  } catch {
    return null
  }
}

/** A length of time that can be missing. */
export const seconds = (value: number | null) => (value === null ? '–' : duration(value * 1000))

const COUNT = new Intl.NumberFormat()
export const formatCount = (value: number) => COUNT.format(value)

const PERCENT = new Intl.NumberFormat(undefined, { style: 'percent', maximumFractionDigits: 1 })

/** Of the attempts that succeeded or failed. */
export function failureRate({ completed, failed }: { completed: number; failed: number }): string {
  if (completed + failed === 0) return '–'
  const rate = failed / (completed + failed)
  // Rounding must not hide the failures.
  return rate > 0 && rate < 0.001 ? `<${PERCENT.format(0.001)}` : PERCENT.format(rate)
}

const RANGE = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' })
const CLOCK = new Intl.DateTimeFormat(undefined, { timeStyle: 'short' })
const DAY = new Intl.DateTimeFormat(undefined, { month: 'short', day: 'numeric' })

export const formatRange = (start: string, end: string) =>
  RANGE.formatRange(new Date(start), new Date(end))
export const formatClock = (value: string) => CLOCK.format(new Date(value))
export const formatDay = (value: string) => DAY.format(new Date(value))

/** 1, 2 or 5 times a power of ten, so that at most 5 steps reach the value. */
export function axisStep(max: number): number {
  if (max <= 0) return 1
  const power = 10 ** Math.floor(Math.log10(max / 5))
  return power * ([1, 2, 5].find((factor) => factor * power * 5 >= max) ?? 10)
}

/** The same for seconds. Above two minutes, the steps are whole minutes, then hours. */
export function axisTimeStep(max: number): number {
  if (max <= 120) return Math.max(0.001, axisStep(max)) // shorter times are shown as 0 ms
  const unit = max <= 7200 ? 60 : 3600
  return unit * Math.max(1, axisStep(max / unit))
}
