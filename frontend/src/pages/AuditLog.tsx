import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { ScrollText } from 'lucide-react'
import { applicationsQuery, auditQuery, type AuditRecord } from '../api'
import { DataTable, type Column } from '../components/DataTable'
import { PageHeader } from '../components/PageHeader'
import { Pager, PageRows, useView } from '../components/Pager'
import { Select } from '../components/Select'
import { EmptyState, Loaded } from '../components/states'
import { Time } from '../components/Time'

function Settings({ record: { settings } }: { record: AuditRecord }) {
  if (!settings) return null
  return (
    <ul className="py-1 font-mono text-code break-words text-muted">
      {Object.entries(settings).map(([name, value]) => (
        <li key={name}>
          {name}: {JSON.stringify(value)}
        </li>
      ))}
    </ul>
  )
}

const COLUMNS: Column<AuditRecord>[] = [
  { label: 'Time', cell: ({ created_at }) => <Time value={created_at} />, wide: true },
  {
    label: 'Change',
    cell: (record) => (
      <div className="py-1">
        <span className="block font-medium">{record.action}</span>
        <span className="block font-mono text-code break-all text-muted md:min-w-48">{record.target}</span>
        <div className="md:hidden">
          <Settings record={record} />
          <span className="block">
            {record.actor}
            {record.application && ` in ${record.application}`}
          </span>
          <Time value={record.created_at} />
        </div>
      </div>
    ),
  },
  { label: 'By', cell: ({ actor }) => <span className="whitespace-nowrap">{actor}</span>, wide: true },
  {
    label: 'Application',
    cell: ({ application }) => (
      <span title={application ?? undefined} className="block max-w-48 truncate">
        {application}
      </span>
    ),
    wide: true,
  },
  { label: 'Settings sent', cell: (record) => <Settings record={record} />, wide: true },
]

export function AuditLog() {
  const view = useView()
  const application = view.params.get('application') ?? ''
  const applications = useQuery(applicationsQuery)
  const records = useQuery({
    ...auditQuery(application, view.cursor),
    placeholderData: keepPreviousData,
  })
  const known = !application || applications.data?.some(({ id }) => id === application)
  return (
    <>
      <PageHeader title="Audit log">
        Who changed what, and when the admin signed in, newest first. Submitting a job is not recorded here.
      </PageHeader>
      <div className="mb-6 flex">
        <Select
          label="Changes in"
          value={application}
          onChange={(event) => view.show({ application: event.target.value, cursor: '' })}
        >
          <option value="">All applications</option>
          {!known && <option value={application}>{application}</option>}
          {applications.data?.map(({ id, name }) => (
            <option key={id} value={id}>
              {name}
            </option>
          ))}
        </Select>
      </div>
      <Loaded query={records}>
        {({ items }) =>
          items.length ? (
            <PageRows query={records}>
              <DataTable label="Audit log" columns={COLUMNS} rows={items} rowKey={({ id }) => id} />
            </PageRows>
          ) : (
            <EmptyState icon={ScrollText} title={view.cursor ? 'No older changes' : 'No changes'}>
              <p>
                {view.cursor
                  ? 'This is the end of the list.'
                  : 'Changes to applications, keys, queues, schedules and jobs appear here.'}
              </p>
            </EmptyState>
          )
        }
      </Loaded>
      <Pager view={view} query={records} />
    </>
  )
}
