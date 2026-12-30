import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { AppWindow, Ban, Copy, KeyRound, Pause, Play, Plus } from 'lucide-react'
import { useState } from 'react'
import { Link, useNavigate, useOutletContext, useParams } from 'react-router'
import {
  applicationsQuery,
  change,
  keysQuery,
  queryClient,
  request,
  type ApiKey,
  type Application,
} from '../api'
import { Button } from '../components/Button'
import { ConfirmDialog } from '../components/ConfirmDialog'
import { DataTable, type Column } from '../components/DataTable'
import { Field } from '../components/Field'
import { FormDialog, readNumber } from '../components/FormDialog'
import { IconAction } from '../components/IconAction'
import { PageHeader } from '../components/PageHeader'
import { Pager, PageRows, useView } from '../components/Pager'
import { EmptyState, Loaded } from '../components/states'
import { StatusBadge } from '../components/StatusBadge'
import { Time } from '../components/Time'
import { useIsDemo } from '../demo'

const refresh = () => queryClient.invalidateQueries({ queryKey: applicationsQuery.queryKey })

export function Applications() {
  const isDemo = useIsDemo()
  const applications = useQuery(applicationsQuery)
  const navigate = useNavigate()
  const [creating, setCreating] = useState(false)
  const [switching, setSwitching] = useState<Application>()

  async function create(data: FormData) {
    const body = { name: data.get('name') }
    const { id } = await request<Application>('/applications', { method: 'POST', body })
    await refresh()
    void navigate(`/applications/${id}`)
  }

  const columns: Column<Application>[] = [
    {
      label: 'Application',
      cell: ({ id, name }) => (
        <Link
          to={`/applications/${id}`}
          title={name}
          className="block max-w-40 truncate font-medium text-primary underline md:max-w-80"
        >
          {name}
        </Link>
      ),
    },
    {
      label: 'State',
      cell: ({ disabled_at }) => <StatusBadge state={disabled_at ? 'disabled' : 'active'} />,
    },
    { label: 'Created', cell: ({ created_at }) => <Time value={created_at} />, wide: true },
    {
      label: 'Action',
      pinned: true,
      cell: (application) => (
        <IconAction
          icon={application.disabled_at ? Play : Pause}
          label={`${application.disabled_at ? 'Enable' : 'Disable'} ${application.name}`}
          onClick={() => setSwitching(application)}
        />
      ),
    },
  ]

  return (
    <>
      <PageHeader title="Applications">
        {isDemo
          ? 'Each one has its own queues, jobs and schedules.'
          : 'Each one has its own queues, jobs, schedules and API keys. Open one to manage its keys.'}
      </PageHeader>
      {!isDemo && (
        <Button className="mb-6" onClick={() => setCreating(true)}>
          <Plus aria-hidden className="size-4" />
          New application
        </Button>
      )}
      <Loaded query={applications}>
        {(found) =>
          found.length ? (
            <DataTable
              label="Applications"
              columns={columns}
              rows={found}
              rowKey={({ id }) => id}
            />
          ) : (
            <EmptyState icon={AppWindow} title="No applications yet">
              <p>Create one, then an API key for it. With the key, a client can submit jobs.</p>
            </EmptyState>
          )
        }
      </Loaded>
      {creating && (
        <FormDialog
          title="New application"
          submitLabel="Create application"
          onSubmit={create}
          onClose={() => setCreating(false)}
        >
          {(errorOf) => (
            <Field label="Name" name="name" autoComplete="off" required error={errorOf('name')} />
          )}
        </FormDialog>
      )}
      {switching && (
        <SwitchDialog application={switching} onClose={() => setSwitching(undefined)} />
      )}
    </>
  )
}

/** Disables an application, or enables it if it is disabled. */
function SwitchDialog({ application, onClose }: { application: Application; onClose: () => void }) {
  const { id, name, disabled_at } = application
  const action = disabled_at ? 'enable' : 'disable'
  return (
    <ConfirmDialog
      title={`${disabled_at ? 'Enable' : 'Disable'} ${name}?`}
      confirmLabel={`${disabled_at ? 'Enable' : 'Disable'} application`}
      danger={!disabled_at}
      onConfirm={async () => {
        await request(`/applications/${id}/${action}`, { method: 'POST' })
        await refresh()
      }}
      onClose={onClose}
    >
      {disabled_at ? (
        <p>
          Its API keys work again, its waiting jobs start within a few seconds, and its schedules
          carry on. Queues that were paused stay paused.
        </p>
      ) : (
        <>
          <p>Until you enable it again:</p>
          <ul className="mt-2 list-disc space-y-1 pl-5">
            <li>its API keys are refused</li>
            <li>none of its waiting jobs start</li>
            <li>its schedules create no jobs</li>
          </ul>
          <p className="mt-2">Jobs that are running finish. Nothing is deleted.</p>
        </>
      )}
    </ConfirmDialog>
  )
}

export function ApplicationPage() {
  return useIsDemo() ? <DemoApplication /> : <ManagedApplication />
}

function DemoApplication() {
  const { id, name, disabled_at } = useOutletContext<Application>()
  return (
    <>
      <PageHeader title={name}>
        <span className="font-mono text-code break-all">{id}</span>
      </PageHeader>
      <StatusBadge state={disabled_at ? 'disabled' : 'active'} />
      <EmptyState icon={KeyRound} title="The demo does not show API keys">
        <Link to="jobs" className="font-medium text-primary underline">
          See its jobs
        </Link>
      </EmptyState>
    </>
  )
}

/** One application with its API keys. */
function ManagedApplication() {
  const { applicationId = '' } = useParams()
  const application = useOutletContext<Application>()
  const view = useView()
  const keys = useQuery({
    ...keysQuery(applicationId, view.cursor),
    placeholderData: keepPreviousData,
  })
  // As it was when asked, so that polling cannot turn "disable" into "enable" under the cursor.
  const [switching, setSwitching] = useState<Application>()
  const [creating, setCreating] = useState(false)
  const [revoking, setRevoking] = useState<ApiKey>()
  // Only here, so that it is gone once this page is left. Never put it in a query or in storage.
  const [newKey, setNewKey] = useState<string>()

  async function create(data: FormData) {
    const body = { name: data.get('name'), expires_in_days: readNumber(data, 'expires_in_days') }
    const { key } = await request<{ key: string }>(`/applications/${applicationId}/keys`, {
      method: 'POST',
      body,
    })
    setNewKey(key)
    await queryClient.invalidateQueries({ queryKey: ['keys', applicationId] })
  }

  function stateOf({ revoked_at, expires_at }: ApiKey) {
    if (revoked_at) return 'revoked'
    return expires_at && Date.parse(expires_at) <= keys.dataUpdatedAt ? 'expired' : 'active'
  }

  const columns: Column<ApiKey>[] = [
    {
      label: 'Key',
      cell: ({ name, prefix }) => (
        <>
          <span title={name} className="block max-w-40 truncate font-medium md:max-w-64">
            {name}
          </span>
          <span className="block font-mono text-code text-muted">tf_{prefix}_…</span>
        </>
      ),
    },
    { label: 'State', cell: (key) => <StatusBadge state={stateOf(key)} /> },
    { label: 'Created', cell: ({ created_at }) => <Time value={created_at} />, wide: true },
    {
      label: 'Expires',
      cell: ({ expires_at }) => (expires_at ? <Time value={expires_at} /> : 'Never'),
      wide: true,
    },
    {
      label: 'Action',
      pinned: true,
      cell: (key) =>
        !key.revoked_at && (
          <IconAction
            icon={Ban}
            label={`Revoke ${key.name} (${key.prefix})`}
            onClick={() => setRevoking(key)}
          />
        ),
    },
  ]

  return (
    <>
      <PageHeader title={application.name}>
        <span className="font-mono text-code break-all">{application.id}</span>
      </PageHeader>
      <div className="mb-8 flex flex-wrap items-center gap-4">
        <StatusBadge state={application.disabled_at ? 'disabled' : 'active'} />
        <Button variant="secondary" onClick={() => setSwitching(application)}>
          {application.disabled_at ? 'Enable' : 'Disable'} application
        </Button>
      </div>

      <div className="mb-4 flex flex-wrap items-center justify-between gap-4">
        <h2 className="text-section">API keys</h2>
        <Button onClick={() => setCreating(true)}>
          <Plus aria-hidden className="size-4" />
          New key
        </Button>
      </div>
      {newKey && <NewKey value={newKey} onDismiss={() => setNewKey(undefined)} />}
      <Loaded query={keys}>
        {({ items }) =>
          items.length ? (
            <PageRows query={keys}>
              <DataTable
                label="API keys"
                columns={columns}
                rows={items}
                rowKey={({ prefix }) => prefix}
              />
            </PageRows>
          ) : (
            <EmptyState icon={KeyRound} title={view.cursor ? 'No older keys' : 'No API keys yet'}>
              <p>
                {view.cursor
                  ? 'This is the end of the list.'
                  : 'A client needs one to create queues and submit jobs.'}
              </p>
            </EmptyState>
          )
        }
      </Loaded>
      <Pager view={view} query={keys} />

      {switching && (
        <SwitchDialog application={switching} onClose={() => setSwitching(undefined)} />
      )}
      {creating && (
        <FormDialog
          title="New API key"
          submitLabel="Create key"
          onSubmit={create}
          onClose={() => setCreating(false)}
        >
          {(errorOf) => (
            <>
              <Field
                label="Name"
                name="name"
                hint="Where it is used, such as a service or a laptop."
                autoComplete="off"
                required
                error={errorOf('name')}
              />
              <Field
                label="Expires after days"
                name="expires_in_days"
                hint="Leave empty for a key that never expires."
                inputMode="numeric"
                autoComplete="off"
                error={errorOf('expires_in_days')}
              />
            </>
          )}
        </FormDialog>
      )}
      {revoking && (
        <ConfirmDialog
          title={`Revoke ${revoking.name}?`}
          confirmLabel="Revoke key"
          danger
          onConfirm={() => change(applicationId, 'keys', `${revoking.prefix}/revoke`)}
          onClose={() => setRevoking(undefined)}
        >
          <p>
            Clients that use <span className="font-mono text-code">tf_{revoking.prefix}_…</span> are
            refused from now on. This cannot be undone.
          </p>
        </ConfirmDialog>
      )}
    </>
  )
}

function NewKey({ value, onDismiss }: { value: string; onDismiss: () => void }) {
  const [copied, setCopied] = useState<boolean>()
  return (
    <section
      aria-label="New key"
      className="mb-6 rounded-card border border-border bg-success-bg p-4 md:p-6"
    >
      <h3 className="text-card">Copy the new key now</h3>
      <p className="mt-1 text-muted">It is not shown again after you leave this page.</p>
      <code className="mt-3 block rounded-input border border-border bg-surface px-3 py-2 font-mono text-code break-all select-all">
        {value}
      </code>
      <div className="mt-3 flex flex-wrap items-center gap-2">
        <Button
          onClick={() =>
            // Without HTTPS, browsers have no clipboard.
            void Promise.resolve()
              .then(() => navigator.clipboard.writeText(value))
              .then(
                () => setCopied(true),
                () => setCopied(false),
              )
          }
        >
          <Copy aria-hidden className="size-4" />
          Copy key
        </Button>
        <Button variant="secondary" onClick={onDismiss}>
          Hide it
        </Button>
        <span role="status">
          {copied === true && 'Copied.'}
          {copied === false && 'The browser did not allow it. Select the key and copy it.'}
        </span>
      </div>
    </section>
  )
}
