import { useMutation } from '@tanstack/react-query'
import { useRef, type ReactNode } from 'react'
import { ApiError, describe } from '../api'
import { Button } from './Button'
import { Dialog } from './Dialog'

type Props = {
  title: string
  submitLabel: string
  /** Must not return a secret: the result is kept in memory for a while. */
  onSubmit: (data: FormData) => Promise<void>
  onClose: () => void
  /** The fields. errorOf(name) is what the API says is wrong with that field. */
  children: (errorOf: (name: string) => string | undefined) => ReactNode
}

/** Render it to open it. It closes once the API has accepted the form. */
export function FormDialog({ title, submitLabel, onSubmit, onClose, children }: Props) {
  const dialog = useRef<HTMLDialogElement>(null)
  const submit = useMutation({ mutationFn: onSubmit, onSuccess: () => dialog.current?.close() })
  const errors = new Map(
    (submit.error instanceof ApiError ? submit.error.details : []).map(({ field, message }) => [
      field.split('.')[1] ?? '', // "body.name"
      message,
    ]),
  )
  const besideFields = [...errors.keys()].some((name) => submit.variables?.has(name))

  return (
    <Dialog title={title} dialog={dialog} onClose={onClose}>
      <form
        className="mt-4 space-y-4"
        onSubmit={(event) => {
          event.preventDefault()
          submit.mutate(new FormData(event.currentTarget))
        }}
      >
        {children((name) => errors.get(name))}
        {submit.isError && !besideFields && (
          <p role="alert" className="text-failed">
            {describe(submit.error)}
          </p>
        )}
        <div className="flex justify-end gap-2">
          <Button variant="secondary" onClick={() => dialog.current?.close()}>
            Cancel
          </Button>
          <Button type="submit" disabled={submit.isPending}>
            {submitLabel}
          </Button>
        </div>
      </form>
    </Dialog>
  )
}

/** What is not a number is sent as it is, so that the API says what is wrong with it. */
export function readNumber(data: FormData, name: string): number | string | null {
  const value = String(data.get(name)).trim()
  if (!value) return null
  return Number.isFinite(Number(value)) ? Number(value) : value
}
