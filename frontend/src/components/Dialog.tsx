import { useEffect, useId, type ReactNode, type RefObject } from 'react'

type Props = {
  title: string
  /** Close it with dialog.current.close(), so that the focus goes back to where it was. */
  dialog: RefObject<HTMLDialogElement | null>
  describedBy?: string
  onClose: () => void
  children: ReactNode
}

/** Render it to open it. It calls onClose once it has closed, for whatever reason. */
export function Dialog({ title, dialog, describedBy, onClose, children }: Props) {
  const id = useId()
  useEffect(() => dialog.current?.showModal(), [dialog])
  return (
    <dialog
      ref={dialog}
      onClose={onClose}
      aria-labelledby={id}
      aria-describedby={describedBy}
      className="m-auto w-[calc(100%-2rem)] max-w-md rounded-dialog border border-border bg-surface p-6 text-text backdrop:bg-black/40"
    >
      <h2 id={id} className="text-section break-words">
        {title}
      </h2>
      {children}
    </dialog>
  )
}
