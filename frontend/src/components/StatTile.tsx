import type { ReactNode } from 'react'

type Props = { label: string; value: ReactNode; children?: ReactNode }

/** One large number, with an optional line that explains it. Use it inside a <dl>. */
export function StatTile({ label, value, children }: Props) {
  return (
    <div className="min-w-0 rounded-card border border-border p-4 lg:p-6">
      <dt className="text-muted">{label}</dt>
      <dd className="mt-2 font-display text-section font-semibold">{value}</dd>
      {children && <dd className="mt-1 text-small text-muted">{children}</dd>}
    </div>
  )
}
