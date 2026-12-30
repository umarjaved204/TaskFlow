import type { ReactNode } from 'react'
import { useIsDemo } from '../demo'

export type Column<T> = {
  label: string
  cell: (row: T) => ReactNode
  /** Left out on phones. The page of the row shows it. */
  wide?: boolean
  numeric?: boolean
  /** Holds actions. Stays in sight when the table scrolls sideways, and is left out in the demo. */
  pinned?: boolean
}

type Props<T> = {
  label: string
  columns: Column<T>[]
  rows: T[]
  rowKey: (row: T) => string
}

export function DataTable<T>({ label, columns: all, rows, rowKey }: Props<T>) {
  const isDemo = useIsDemo()
  const columns = all.filter(({ pinned }) => !(pinned && isDemo))
  const look = ({ wide, numeric, pinned }: Column<T>) =>
    `border-b border-border px-2 first:pl-0 last:pr-0 md:px-3 ${wide ? 'hidden md:table-cell' : ''} ${
      numeric ? 'text-right whitespace-nowrap tabular-nums' : 'text-left'
    } ${pinned ? 'sticky right-0 bg-surface group-hover:bg-surface-muted' : ''}`
  return (
    // A header cannot stick to the page from inside a box that scrolls sideways.
    <div className="overflow-x-auto xl:overflow-visible">
      <table aria-label={label} className="w-full border-separate border-spacing-0">
        <thead>
          <tr>
            {columns.map((column) => (
              <th
                key={column.label}
                scope="col"
                className={`h-10 bg-surface text-label font-medium whitespace-nowrap text-muted xl:sticky xl:top-16 ${look(column)}`}
              >
                {column.label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={rowKey(row)} className="group hover:bg-surface-muted">
              {columns.map((column) => (
                <td key={column.label} className={`h-12 ${look(column)}`}>
                  {column.cell(row)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
