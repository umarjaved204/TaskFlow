import { useQuery } from '@tanstack/react-query'
import { Hourglass, SearchX } from 'lucide-react'
import { useState, type ReactNode } from 'react'
import { useParams } from 'react-router'
import { change, jobQuery, type Attempt, type Job } from '../api'
import { Button } from '../components/Button'
import { CodeBlock } from '../components/CodeBlock'
import { ConfirmDialog } from '../components/ConfirmDialog'
import { PageHeader } from '../components/PageHeader'
import { EmptyState, Loaded } from '../components/states'
import { StatusBadge } from '../components/StatusBadge'
import { Time } from '../components/Time'
import { useIsDemo } from '../demo'
import { between, duration } from '../format'
import { REASONS, RetryDialog, shownState } from './job-parts'

const ENDED = ['completed', 'failed', 'cancelled']

export function JobPage() {
  const { applicationId = '', jobId = '' } = useParams()
  const query = useQuery(jobQuery(applicationId, jobId))
  return (
    <>
      <PageHeader title="Job">
        <span className="font-mono text-code break-all">{jobId}</span>
      </PageHeader>
      <Loaded query={query}>
        {(found) =>
          found ? (
            <Details {...found} applicationId={applicationId} now={query.dataUpdatedAt} />
          ) : (
            <EmptyState icon={SearchX} title="Job not found">
              <p>This application has no job with this ID. It may belong to another one.</p>
            </EmptyState>
          )
        }
      </Loaded>
    </>
  )
}

type DetailsProps = { job: Job; attempts: Attempt[]; applicationId: string; now: number }

function Details({ job, attempts, applicationId, now }: DetailsProps) {
  const isDemo = useIsDemo()
  const [asking, setAsking] = useState<'cancel' | 'retry'>()
  const state = shownState(job)
  const ended = ENDED.includes(job.status)
  const close = () => setAsking(undefined)

  return (
    <div className="space-y-8">
      <div className="flex min-h-10 flex-wrap items-center gap-4">
        <div role="status">
          <StatusBadge state={state} />
        </div>
        {!isDemo && !ended && state !== 'stopping' && (
          <Button variant="secondary" onClick={() => setAsking('cancel')}>
            Cancel job
          </Button>
        )}
        {!isDemo && job.status === 'failed' && (
          <Button onClick={() => setAsking('retry')}>Retry job</Button>
        )}
      </div>
      {state === 'stopping' && (
        <p className="flex items-start gap-2 rounded-input bg-warning-bg px-4 py-3 text-warning">
          <Hourglass aria-hidden className="mt-0.5 size-4 shrink-0" />
          <span>
            <strong>Stopping.</strong> The worker was asked to stop this job. That usually takes up
            to 11 seconds. If the job finishes first, it is completed.
          </span>
        </p>
      )}

      <Facts>
        <Fact label="Task">{job.task}</Fact>
        <Fact label="Queue">{job.queue}</Fact>
        <Fact label="Priority">{job.priority}</Fact>
        <Fact label="Failures">
          {job.failure_count}, with up to {job.max_retries}{' '}
          {job.max_retries === 1 ? 'retry' : 'retries'}
        </Fact>
        {job.failure_reason && <Fact label="Why it failed">{REASONS[job.failure_reason]}</Fact>}
        <Fact label="Timeout">{duration(job.timeout_seconds * 1000)}</Fact>
        <Fact label="Created">
          <Time value={job.created_at} />
        </Fact>
        {!ended && job.status !== 'running' && (
          <Fact
            label={
              job.status === 'scheduled'
                ? 'Runs at'
                : job.status === 'retrying'
                  ? 'Next attempt at'
                  : 'Waiting since'
            }
          >
            <Time value={job.ready_at} />
          </Fact>
        )}
        {job.schedule && <Fact label="Schedule">{job.schedule}</Fact>}
        {job.scheduled_for && (
          <Fact label="Scheduled for">
            <Time value={job.scheduled_for} />
          </Fact>
        )}
      </Facts>

      <Section title="Payload">
        <CodeBlock label="Payload" value={job.payload} />
      </Section>

      <Section title="Result">
        {job.status === 'completed' ? (
          <CodeBlock label="Result" value={job.result} />
        ) : (
          <p className="text-muted">
            {ended ? 'None, because the job did not complete.' : 'No result yet.'}
          </p>
        )}
      </Section>

      {job.error_type !== null && (
        <Section title="Latest error">
          <ErrorText type={job.error_type} message={job.error_message} />
        </Section>
      )}

      <Section title="Attempts">
        {attempts.length ? (
          <ol aria-label="Attempts, newest first" className="border-t border-border">
            {attempts.map((attempt) => (
              <AttemptItem key={attempt.attempt} attempt={attempt} state={state} now={now} />
            ))}
          </ol>
        ) : (
          <p className="text-muted">No worker has started this job.</p>
        )}
      </Section>

      {asking === 'cancel' && (
        <ConfirmDialog
          title="Cancel this job?"
          confirmLabel="Cancel job"
          dismissLabel="Keep job"
          danger
          onConfirm={() => change(applicationId, 'jobs', `${job.id}/cancel`)}
          onClose={close}
        >
          <p>
            If it is waiting, it never runs. If it is running, its worker stops it. What it has
            already done is not undone.
          </p>
        </ConfirmDialog>
      )}
      {asking === 'retry' && (
        <RetryDialog
          job={job}
          onConfirm={() => change(applicationId, 'jobs', `${job.id}/retry`)}
          onClose={close}
        />
      )}
    </div>
  )
}

type AttemptProps = { attempt: Attempt; state: ReturnType<typeof shownState>; now: number }

function AttemptItem({ attempt, state, now }: AttemptProps) {
  const { outcome, ready_at, started_at, finished_at, retry_delay_seconds, error_type } = attempt
  return (
    <li className="space-y-3 border-b border-border py-4">
      <div className="flex items-center gap-3">
        <h3 className="text-card">Attempt {attempt.attempt}</h3>
        <StatusBadge state={outcome ?? (state === 'stopping' ? 'stopping' : 'running')} />
      </div>
      <Facts>
        <Fact label="Started">
          <Time value={started_at} />
        </Fact>
        <Fact label="Waited">{between(ready_at, started_at)}</Fact>
        <Fact label={finished_at ? 'Ran for' : 'Running for'}>
          {between(started_at, finished_at ?? now)}
        </Fact>
        {retry_delay_seconds !== null && (
          <Fact label="Wait before the next">{duration(retry_delay_seconds * 1000)}</Fact>
        )}
      </Facts>
      {error_type !== null && <ErrorText type={error_type} message={attempt.error_message} />}
    </li>
  )
}

function ErrorText({ type, message }: { type: string; message: string | null }) {
  return (
    <div className="max-h-60 overflow-auto rounded-input bg-failed-bg px-4 py-3 font-mono text-code break-words whitespace-pre-wrap text-failed">
      <strong>{type}</strong>
      {message && `\n${message}`}
    </div>
  )
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section>
      <h2 className="mb-3 text-section">{title}</h2>
      {children}
    </section>
  )
}

function Facts({ children }: { children: ReactNode }) {
  return <dl className="grid grid-cols-2 gap-4 md:grid-cols-3 xl:grid-cols-4">{children}</dl>
}

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="min-w-0">
      <dt className="text-label text-muted">{label}</dt>
      <dd className="mt-0.5 break-words tabular-nums [&_time]:whitespace-normal">{children}</dd>
    </div>
  )
}
