import { useId, type ComponentProps } from 'react'

type Props = ComponentProps<'input'> & { label: string; error?: string }

export function Field({ label, error, ...props }: Props) {
  const id = useId()
  return (
    <div>
      <label htmlFor={id} className="mb-1.5 block font-medium">
        {label}
      </label>
      <input
        id={id}
        aria-invalid={error !== undefined}
        aria-describedby={error && `${id}-error`}
        // 16px on phones, or iOS zooms in on focus.
        className="h-10 w-full rounded-input border border-border bg-surface px-3 text-base aria-invalid:border-failed md:text-body"
        {...props}
      />
      {error && (
        <p id={`${id}-error`} role="alert" className="mt-1.5 text-small text-failed">
          {error}
        </p>
      )}
    </div>
  )
}
