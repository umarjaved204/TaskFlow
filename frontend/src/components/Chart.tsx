import { useState, type ReactNode } from 'react'
import { formatRange } from '../format'

export type Series = {
  name: string
  /** A background class. Take the dot colours of the states. */
  colour: string
  /** One for each bucket. Null if there is nothing to show, which is not the same as 0. */
  values: (number | null)[]
}

type Props = {
  title: string
  buckets: { start: string; end: string }[]
  series: Series[]
  /** On top of each other, for parts of a whole. Otherwise side by side. */
  stacked?: boolean
  format: (value: number) => string
  /** The label of a bucket on the axis. */
  formatStart: (start: string) => string
  /** The distance between two lines of the axis, for a chart that goes up to this value. */
  stepFor: (max: number) => number
  /** The same numbers as a table. */
  children: ReactNode
}

/** Columns over time. The table has every number, so screen readers skip the drawing. */
export function Chart({
  title,
  buckets,
  series,
  stacked = false,
  format,
  formatStart,
  stepFor,
  children,
}: Props) {
  const [active, setActive] = useState<number>()
  const shown = active === undefined ? undefined : buckets[active]
  const heights = buckets.map((_, index) => {
    const values = series.map(({ values }) => values[index] ?? 0)
    return stacked ? values.reduce((sum, value) => sum + value, 0) : Math.max(...values)
  })
  const max = Math.max(...heights)
  const step = stepFor(max)
  const lines = Math.max(1, Math.ceil(max / step))
  const top = lines * step
  const labelEvery = Math.ceil(buckets.length / 4) // four fit on a phone
  return (
    <section className="min-w-0">
      <h2 className="text-section">{title}</h2>
      <div aria-hidden>
        <p className="mt-2 text-small text-muted">
          {shown ? formatRange(shown.start, shown.end) : 'Point at a column to see its numbers.'}
        </p>
        <ul className="mt-1 mb-6 flex flex-wrap gap-x-6 gap-y-1">
          {series.map(({ name, colour, values }) => {
            const value = active === undefined ? undefined : values[active]
            return (
              <li key={name} className="flex items-center gap-2">
                <span className={`size-2.5 rounded-xs forced-color-adjust-none ${colour}`} />
                <span className="text-muted">{name}</span>
                {shown && (
                  <strong className="font-semibold tabular-nums">
                    {value == null ? '–' : format(value)}
                  </strong>
                )}
              </li>
            )
          })}
        </ul>
        <div className="flex gap-2 pb-6">
          <div className="grid h-48 text-label text-muted tabular-nums">
            {Array.from({ length: lines + 1 }, (_, line) => (
              <span
                key={line}
                className="col-start-1 row-start-1 h-0 text-right leading-0 whitespace-nowrap"
                style={{ marginTop: `${(12 * (lines - line)) / lines}rem` }}
              >
                {format(line * step)}
              </span>
            ))}
          </div>
          <div className="relative h-48 min-w-0 flex-1" onPointerLeave={() => setActive(undefined)}>
            {Array.from({ length: lines + 1 }, (_, line) => (
              <div
                key={line}
                className="absolute inset-x-0 border-t border-border"
                style={{ bottom: `${(100 * line) / lines}%` }}
              />
            ))}
            <div className="absolute inset-0 flex">
              {buckets.map(({ start }, index) => (
                <div
                  key={index}
                  data-bucket={index}
                  onPointerEnter={() => setActive(index)}
                  onPointerDown={() => setActive(index)}
                  className={`relative flex min-w-0 flex-1 gap-0.5 px-px ${
                    stacked ? 'flex-col-reverse items-center' : 'items-end justify-center'
                  } ${index === active ? 'bg-text/5' : ''}`}
                >
                  {index % labelEvery === 0 && (
                    <span className="absolute top-full left-0 pt-1.5 text-label whitespace-nowrap text-muted">
                      {formatStart(start)}
                    </span>
                  )}
                  {series.map(({ name, colour, values }) => {
                    const value = values[index]
                    return value ? (
                      <div
                        key={name}
                        // At least 2px, so that one failure among thousands of runs is seen.
                        className={`min-h-0.5 w-full max-w-6 forced-color-adjust-none ${
                          stacked ? 'last:rounded-t-sm' : 'rounded-t-sm'
                        } ${colour}`}
                        style={{ height: `${(100 * value) / top}%` }}
                      />
                    ) : null
                  })}
                </div>
              ))}
            </div>
          </div>
        </div>
      </div>
      <details className="mt-2">
        <summary className="w-fit cursor-pointer font-medium text-primary">Show as a table</summary>
        <div className="mt-2">{children}</div>
      </details>
    </section>
  )
}
