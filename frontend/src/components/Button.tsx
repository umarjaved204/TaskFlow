import type { ComponentProps } from 'react'

const VARIANTS = {
  primary: 'bg-primary text-white shadow-subtle hover:bg-primary-hover',
  secondary: 'border border-border bg-surface shadow-subtle hover:bg-surface-muted',
  ghost: 'hover:bg-surface-muted',
  danger: 'bg-failed text-white shadow-subtle hover:bg-failed-hover',
}

type Props = ComponentProps<'button'> & {
  variant?: keyof typeof VARIANTS
  /** Holds only an icon. It then needs an aria-label. */
  icon?: boolean
}

export function Button({ variant = 'primary', icon, className = '', ...props }: Props) {
  return (
    <button
      type="button"
      className={`inline-flex items-center justify-center gap-2 rounded-full font-medium whitespace-nowrap transition-colors active:opacity-90 disabled:pointer-events-none disabled:opacity-50 aria-disabled:opacity-50 ${icon ? 'size-11 shrink-0' : 'h-10 px-4'} ${VARIANTS[variant]} ${className}`}
      {...props}
    />
  )
}
