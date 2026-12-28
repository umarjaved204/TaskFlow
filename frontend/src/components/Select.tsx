import type { ComponentProps } from 'react'

export function Select({ label, children, ...props }: ComponentProps<'select'> & { label: string }) {
  return (
    <label className="block min-w-0">
      <span className="mb-1.5 block font-medium">{label}</span>
      <select
        // 16px on phones, or iOS zooms in on focus.
        className="h-10 w-full min-w-36 rounded-input border border-border bg-surface px-3 text-base md:text-body"
        {...props}
      >
        {children}
      </select>
    </label>
  )
}
