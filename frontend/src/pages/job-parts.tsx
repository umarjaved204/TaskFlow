import type { JobSummary } from '../api'
import { ConfirmDialog } from '../components/ConfirmDialog'

export const REASONS = {
  retries_exhausted: 'Out of retries',
  non_retryable: 'Cannot be retried automatically',
}

/** A running job that was cancelled is still running until its worker has stopped it. */
export function shownState({ status, cancel_requested_at }: JobSummary) {
  return status === 'running' && cancel_requested_at ? 'stopping' : status
}

type Props = { job: JobSummary; onConfirm: () => Promise<unknown>; onClose: () => void }

export function RetryDialog({ job, onConfirm, onClose }: Props) {
  return (
    <ConfirmDialog
      title="Retry this job?"
      confirmLabel="Retry job"
      onConfirm={onConfirm}
      onClose={onClose}
    >
      <p>
        <span className="font-mono text-code break-words">{job.task}</span> runs again, with all of
        its retries. If the cause is not fixed, it will most likely fail again.
      </p>
    </ConfirmDialog>
  )
}
