import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { Activity } from 'lucide-react'
import { Link } from 'react-router'
import { workersQuery, type Worker } from '../api'
import { DataTable, type Column } from '../components/DataTable'
import { PageHeader } from '../components/PageHeader'
import { Pager, PageRows, useView } from '../components/Pager'
import { EmptyState, Loaded } from '../components/states'
import { StatusBadge } from '../components/StatusBadge'
import { Time } from '../components/Time'

const COLUMNS: Column<Worker>[] = [
  {
    label: 'Host',
    cell: ({ host, state }) => (
      <>
        <span title={host} className="block max-w-28 truncate font-mono text-code md:max-w-48">
          {host}
        </span>
        <span className="md:hidden">
          <StatusBadge state={state} />
        </span>
      </>
    ),
  },
  { label: 'State', cell: ({ state }) => <StatusBadge state={state} />, wide: true },
  { label: 'Busy slots', cell: ({ busy, slots }) => `${busy} of ${slots}`, numeric: true },
  {
    label: 'Queues',
    cell: ({ queues }) =>
      queues ? (
        <ul className="py-1">
          {queues.map((name) => (
            <li key={name} title={name} className="max-w-48 truncate">
              {name}
            </li>
          ))}
        </ul>
      ) : (
        <span className="text-muted">All</span>
      ),
    wide: true,
  },
  {
    label: 'Running jobs',
    cell: ({ jobs }) =>
      jobs.length ? (
        <ul className="py-1">
          {jobs.map(({ id, application_id, task }) => (
            <li key={id} className="flex flex-wrap items-baseline gap-x-2">
              <Link
                to={`/applications/${application_id}/jobs/${id}`}
                title={id}
                className="font-mono text-code text-primary underline"
              >
                {id.slice(-12)}
              </Link>
              <span title={task} className="max-w-28 truncate text-muted md:max-w-48">
                {task}
              </span>
            </li>
          ))}
        </ul>
      ) : (
        <span className="text-muted">None</span>
      ),
  },
  { label: 'Last seen', cell: ({ last_seen_at }) => <Time value={last_seen_at} />, wide: true },
  { label: 'Started', cell: ({ started_at }) => <Time value={started_at} />, wide: true },
]

export function Workers() {
  const view = useView()
  const workers = useQuery({ ...workersQuery(view.cursor), placeholderData: keepPreviousData })
  return (
    <>
      <PageHeader title="Workers">
        Those seen in the last 24 hours, newest first. A worker that is silent for 30 seconds is
        shown as dead.
      </PageHeader>
      <Loaded query={workers}>
        {({ items }) =>
          items.length ? (
            <PageRows query={workers}>
              <DataTable label="Workers" columns={COLUMNS} rows={items} rowKey={({ id }) => id} />
            </PageRows>
          ) : (
            <EmptyState icon={Activity} title={view.cursor ? 'No older workers' : 'No workers'}>
              <p>
                {view.cursor
                  ? 'This is the end of the list.'
                  : 'None was seen in the last 24 hours, so no jobs run. Start one to change that.'}
              </p>
            </EmptyState>
          )
        }
      </Loaded>
      <Pager view={view} query={workers} />
    </>
  )
}
