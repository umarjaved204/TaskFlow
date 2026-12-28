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
