import { useId, type ComponentProps } from 'react'

type Props = ComponentProps<'input'> & { label: string; hint?: string; error?: string }

export function Field({ label, hint, error, ...props }: Props) {
  const id = useId()
  return (
    <div>
      <label htmlFor={id} className="mb-1.5 block font-medium">
        {label}
      </label>
      <input
        id={id}
        aria-invalid={error !== undefined}
        aria-describedby={`${hint ? `${id}-hint` : ''} ${error ? `${id}-error` : ''}`.trim() || undefined}
        // 16px on phones, or iOS zooms in on focus.
        className="h-10 w-full rounded-input border border-border bg-surface px-3 text-base aria-invalid:border-failed md:text-body"
        {...props}
      />
      {hint && (
        <p id={`${id}-hint`} className="mt-1 text-small text-muted">
          {hint}
        </p>
      )}
      {error && (
        <p id={`${id}-error`} role="alert" className="mt-1.5 text-small text-failed">
          {error}
        </p>
      )}
    </div>
  )
}
