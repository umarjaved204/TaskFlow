import { formatTime } from '../format'

/** In the timezone of the browser. */
export function Time({ value }: { value: string }) {
  return (
    <time dateTime={value} className="whitespace-nowrap tabular-nums">
      {formatTime(value)}
    </time>
  )
}
