import { useMutation } from '@tanstack/react-query'
import { useEffect, useId, useRef, type ReactNode } from 'react'
import { describe } from '../api'
import { Button } from './Button'

type Props = {
  title: string
  /** What will happen. */
  children: ReactNode
  confirmLabel: string
  /** Set it if "Cancel" could be taken for the action. */
  dismissLabel?: string
  danger?: boolean
  onConfirm: () => Promise<unknown>
  onClose: () => void
}

/** Render it to open it. It calls onClose once it has closed, for whatever reason. */
export function ConfirmDialog({
  title,
  children,
  confirmLabel,
  dismissLabel = 'Cancel',
  danger,
  onConfirm,
  onClose,
}: Props) {
  const id = useId()
  const dialog = useRef<HTMLDialogElement>(null)
  const action = useMutation({ mutationFn: onConfirm, onSuccess: () => dialog.current?.close() })
  useEffect(() => dialog.current?.showModal(), [])

  return (
    <dialog
      ref={dialog}
      onClose={onClose}
      aria-labelledby={`${id}-title`}
      aria-describedby={`${id}-text`}
      className="m-auto w-[calc(100%-2rem)] max-w-md rounded-dialog border border-border bg-surface p-6 text-text backdrop:bg-black/40"
    >
      <h2 id={`${id}-title`} className="text-section">
        {title}
      </h2>
      <div id={`${id}-text`} className="mt-2 text-muted">
        {children}
      </div>
      {action.isError && (
        <p role="alert" className="mt-4 text-failed">
          {describe(action.error)}
        </p>
      )}
      {/* Dismissing comes first, so it has the focus when the dialog opens. */}
      <div className="mt-6 flex flex-wrap justify-end gap-2">
        <Button variant="secondary" onClick={() => dialog.current?.close()}>
          {dismissLabel}
        </Button>
        <Button
          variant={danger ? 'danger' : 'primary'}
          disabled={action.isPending}
          onClick={() => action.mutate()}
        >
          {confirmLabel}
        </Button>
      </div>
    </dialog>
  )
}
