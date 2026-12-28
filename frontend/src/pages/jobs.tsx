import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { ChevronLeft, ChevronRight, CircleCheck, ListChecks } from 'lucide-react'
import { useState, type ReactNode } from 'react'
import { Link, useLocation, useNavigate, useParams, useSearchParams } from 'react-router'
import {
  change,
  jobsQuery,
  queuesQuery,
  type JobFilter,
  type JobStatus,
  type JobSummary,
} from '../api'
import { Button } from '../components/Button'
import { DataTable, type Column } from '../components/DataTable'
import { Field } from '../components/Field'
import { PageHeader } from '../components/PageHeader'
import { Select } from '../components/Select'
import { EmptyState, Loaded } from '../components/states'
import { StatusBadge } from '../components/StatusBadge'
import { Time } from '../components/Time'
import { REASONS, RetryDialog, shownState } from './job-parts'

const STATUSES: JobStatus[] = [
  'scheduled',
  'pending',
  'queued',
  'running',
  'retrying',
  'completed',
  'failed',
  'cancelled',
]
const UUID = /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i

const text = (value: string) => (
  <span title={value} className="block max-w-28 truncate md:max-w-48">
    {value}
  </span>
)

const ID: Column<JobSummary> = {
  label: 'Job',
  // The end of an ID is random. Its start is the time, so neighbours look the same.
  cell: ({ id }) => (
    <Link
      to={`../jobs/${id}`}
      title={id}
      className="font-mono text-code whitespace-nowrap text-primary underline"
    >
      {id.slice(-12)}
    </Link>
  ),
}
const TASK: Column<JobSummary> = { label: 'Task', cell: ({ task }) => text(task) }
const QUEUE: Column<JobSummary> = { label: 'Queue', cell: ({ queue }) => text(queue), wide: true }
const CREATED: Column<JobSummary> = {
  label: 'Created',
  cell: ({ created_at }) => <Time value={created_at} />,
  wide: true,
}

const JOB_COLUMNS: Column<JobSummary>[] = [
  ID,
  TASK,
  { label: 'State', cell: (job) => <StatusBadge state={shownState(job)} /> },
  QUEUE,
  { label: 'Priority', cell: ({ priority }) => priority, wide: true, numeric: true },
  CREATED,
]

export function Jobs() {
  const [params] = useSearchParams()
  const status = STATUSES.find((known) => known === params.get('status')) ?? ''
  return (
    <>
      <PageHeader title="Jobs">Newest first.</PageHeader>
      <JobList label="Jobs" columns={JOB_COLUMNS} status={status} choosesStatus>
        <EmptyState icon={ListChecks} title="No jobs yet">
          <p>Jobs appear here once a client submits them to a queue.</p>
        </EmptyState>
      </JobList>
    </>
  )
}

export function FailedJobs() {
  const { applicationId = '' } = useParams()
  const [retrying, setRetrying] = useState<JobSummary>()
  const columns: Column<JobSummary>[] = [
    ID,
    { ...TASK, wide: true },
    QUEUE,
    {
      label: 'Reason',
      cell: ({ failure_reason }) => failure_reason && REASONS[failure_reason],
    },
    { label: 'Failures', cell: ({ failure_count }) => failure_count, wide: true, numeric: true },
    CREATED,
    {
      label: 'Action',
      pinned: true,
      cell: (job) => (
        <Button
          variant="secondary"
          aria-label={`Retry job ${job.id}`}
          onClick={() => setRetrying(job)}
        >
          Retry
        </Button>
      ),
    },
  ]
  return (
    <>
      <PageHeader title="Failed jobs">
        Jobs that will not be tried again by themselves, newest first. Open one to see its error.
      </PageHeader>
      <JobList label="Failed jobs" columns={columns} status="failed">
        <EmptyState icon={CircleCheck} title="No failed jobs">
          <p>A job appears here when it has used up its retries, or cannot be retried.</p>
        </EmptyState>
      </JobList>
      {/* Not in the row, which can disappear while the dialog is open. */}
      {retrying && (
        <RetryDialog
          job={retrying}
          onConfirm={() => change(applicationId, 'jobs', `${retrying.id}/retry`)}
          onClose={() => setRetrying(undefined)}
        />
      )}
    </>
  )
}

type JobListProps = {
  label: string
  columns: Column<JobSummary>[]
  status: JobStatus | ''
  choosesStatus?: boolean
  /** Shown if there are no jobs at all. */
  children: ReactNode
}

/** The filters and the position are in the address, so a view can be reloaded and bookmarked. */
function JobList({ label, columns, status, choosesStatus, children }: JobListProps) {
  const { applicationId = '' } = useParams()
  const [params, setParams] = useSearchParams()
  const { state } = useLocation()
  const filter: JobFilter = {
    queue: params.get('queue') ?? '',
    status,
    cursor: params.get('cursor') ?? '',
  }
  const { cursor } = filter
  // The API only pages towards older jobs. The browser's history entry remembers the way back.
  const newer: string[] = state?.newer ?? []
  // The old rows stay until the new ones arrive, so the focus stays on the pager.
  const jobs = useQuery({
    ...jobsQuery(applicationId, filter),
    placeholderData: keepPreviousData,
  })
  const queues = useQuery(queuesQuery(applicationId))
  const names = new Set(queues.data?.items.map(({ name }) => name))
  if (filter.queue) names.add(filter.queue)

  function show(values: Record<string, string>, trail: string[] = []) {
    const next = new URLSearchParams(params)
    for (const [name, value] of Object.entries(values)) {
      if (value) next.set(name, value)
      else next.delete(name)
    }
    setParams(next, { state: { newer: trail } })
  }

  const older = jobs.data?.next_cursor
  return (
    <>
      <div className="mb-6 flex flex-wrap items-start gap-4">
        <Select
          label="Queue"
          value={filter.queue}
          onChange={(event) => show({ queue: event.target.value, cursor: '' })}
        >
          <option value="">All queues</option>
          {[...names].sort().map((name) => (
            <option key={name}>{name}</option>
          ))}
        </Select>
        {choosesStatus && (
          <Select
            label="State"
            value={status}
            onChange={(event) => show({ status: event.target.value, cursor: '' })}
          >
            <option value="">All states</option>
            {STATUSES.map((name) => (
              <option key={name} value={name}>
                {name[0]?.toUpperCase() + name.slice(1)}
              </option>
            ))}
          </Select>
        )}
        {choosesStatus && <OpenJob />}
      </div>
      <Loaded query={jobs}>
        {({ items }) => {
          if (items.length) {
            return (
              <div
                aria-busy={jobs.isPlaceholderData}
                className={jobs.isPlaceholderData ? 'opacity-50' : ''}
              >
                <DataTable label={label} columns={columns} rows={items} rowKey={({ id }) => id} />
              </div>
            )
          }
          if (!cursor && !filter.queue && (!choosesStatus || !status)) return children
          return (
            <EmptyState icon={ListChecks} title={cursor ? 'No older jobs' : 'No matching jobs'}>
              <p>{cursor ? 'This is the end of the list.' : 'Choose another filter.'}</p>
            </EmptyState>
          )
        }}
      </Loaded>
      {(cursor || older) && (
        <nav aria-label="Pages" className="mt-6 flex justify-end gap-2">
          <Button
            variant="secondary"
            disabled={!cursor}
            onClick={() => show({ cursor: newer.at(-1) ?? '' }, newer.slice(0, -1))}
          >
            <ChevronLeft aria-hidden className="size-4" />
            {/* A bookmarked page does not know the one before it. */}
            {cursor && !newer.length ? 'Newest' : 'Newer'}
          </Button>
          <Button
            variant="secondary"
            disabled={!older}
            // Not disabled while it loads, because that would take the focus away.
            aria-disabled={jobs.isPlaceholderData}
            onClick={() => {
              if (older && !jobs.isPlaceholderData) show({ cursor: older }, [...newer, cursor])
            }}
          >
            Older
            <ChevronRight aria-hidden className="size-4" />
          </Button>
        </nav>
      )}
    </>
  )
}

function OpenJob() {
  const navigate = useNavigate()
  const { applicationId } = useParams()
  const [invalid, setInvalid] = useState(false)
  return (
    <form
      className="flex w-full items-start gap-2 sm:w-auto xl:ml-auto"
      onSubmit={(event) => {
        event.preventDefault()
        const id = String(new FormData(event.currentTarget).get('id')).trim()
        if (UUID.test(id)) void navigate(`/applications/${applicationId}/jobs/${id}`)
        else setInvalid(true)
      }}
    >
      <div className="min-w-0 flex-1 sm:w-80">
        <Field
          label="Job ID"
          name="id"
          autoComplete="off"
          spellCheck={false}
          onChange={() => setInvalid(false)}
          error={invalid ? 'Enter a whole job ID.' : undefined}
        />
      </div>
      {/* Level with the input, below its label. */}
      <Button type="submit" variant="secondary" className="mt-[27px]">
        Open
      </Button>
    </form>
  )
}
