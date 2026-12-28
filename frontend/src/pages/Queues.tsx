import { useQuery } from '@tanstack/react-query'
import { Layers, Pause, Pencil, Play } from 'lucide-react'
import { useState } from 'react'
import { useParams } from 'react-router'
import { change, queuesQuery, type Queue, type QueueSettings } from '../api'
import { ConfirmDialog } from '../components/ConfirmDialog'
import { DataTable, type Column } from '../components/DataTable'
import { Field } from '../components/Field'
import { FormDialog, readNumber } from '../components/FormDialog'
import { IconAction } from '../components/IconAction'
import { PageHeader } from '../components/PageHeader'
import { EmptyState, Loaded } from '../components/states'
import { StatusBadge } from '../components/StatusBadge'
import { duration } from '../format'

const seconds = (value: number) => duration(value * 1000)

export function Queues() {
  const { applicationId = '' } = useParams()
  const queues = useQuery(queuesQuery(applicationId))
  const [asking, setAsking] = useState<{ action: 'pause' | 'resume' | 'edit'; queue: Queue }>()
  const close = () => setAsking(undefined)

  const columns: Column<Queue>[] = [
    {
      label: 'Queue',
      cell: ({ name, paused_at }) => (
        <>
          <span title={name} className="block max-w-28 truncate font-medium md:max-w-48">
            {name}
          </span>
          {paused_at && (
            <span className="md:hidden">
              <StatusBadge state="paused" />
            </span>
          )}
        </>
      ),
    },
    {
      label: 'State',
      cell: ({ paused_at }) => <StatusBadge state={paused_at ? 'paused' : 'active'} />,
      wide: true,
    },
    { label: 'Waiting', cell: ({ waiting }) => waiting.toLocaleString(), numeric: true },
    {
      label: 'Running',
      cell: ({ running, concurrency_limit }) =>
        concurrency_limit === null ? running : `${running} of ${concurrency_limit}`,
      numeric: true,
    },
    {
      label: 'Timeout',
      cell: ({ default_timeout_seconds }) => seconds(default_timeout_seconds),
      wide: true,
      numeric: true,
    },
    {
      label: 'Retries',
      cell: ({ max_retries }) => max_retries,
      wide: true,
      numeric: true,
    },
    {
      label: 'Retry delay',
      cell: (queue) => (
        <span className="whitespace-nowrap">
          {seconds(queue.retry_initial_delay_seconds)} × {queue.retry_multiplier}, up to{' '}
          {seconds(queue.retry_max_delay_seconds)}
        </span>
      ),
      wide: true,
    },
    {
      label: 'Actions',
      pinned: true,
      cell: (queue) => (
        <div className="flex">
          {queue.paused_at ? (
            <IconAction
              icon={Play}
              label={`Resume ${queue.name}`}
              onClick={() => setAsking({ action: 'resume', queue })}
            />
          ) : (
            <IconAction
              icon={Pause}
              label={`Pause ${queue.name}`}
              onClick={() => setAsking({ action: 'pause', queue })}
            />
          )}
          <IconAction
            icon={Pencil}
            label={`Edit ${queue.name}`}
            onClick={() => setAsking({ action: 'edit', queue })}
          />
        </div>
      ),
    },
  ]

  return (
    <>
      <PageHeader title="Queues">
        Waiting jobs could start now. Scheduled and retrying ones are not counted.
      </PageHeader>
      <Loaded query={queues}>
        {({ items }) =>
          items.length ? (
            <DataTable label="Queues" columns={columns} rows={items} rowKey={({ name }) => name} />
          ) : (
            <EmptyState icon={Layers} title="No queues yet">
              <p>
                A client creates them with <code className="font-mono">POST /api/v1/queues</code>.
              </p>
            </EmptyState>
          )
        }
      </Loaded>
      {asking?.action === 'edit' && (
        <EditQueue applicationId={applicationId} queue={asking.queue} onClose={close} />
      )}
      {asking?.action === 'pause' && (
        <ConfirmDialog
          title={`Pause ${asking.queue.name}?`}
          confirmLabel="Pause queue"
          danger
          onConfirm={() => change(applicationId, 'queues', `${asking.queue.name}/pause`)}
          onClose={close}
        >
          <p>
            No more of its jobs start until you resume it. Running jobs carry on, and new ones are
            accepted and wait.
          </p>
        </ConfirmDialog>
      )}
      {asking?.action === 'resume' && (
        <ConfirmDialog
          title={`Resume ${asking.queue.name}?`}
          confirmLabel="Resume queue"
          onConfirm={() => change(applicationId, 'queues', `${asking.queue.name}/resume`)}
          onClose={close}
        >
          <p>Its waiting jobs can start again. Workers take a few seconds to notice.</p>
        </ConfirmDialog>
      )}
    </>
  )
}

const SETTINGS: { name: keyof QueueSettings; label: string; hint?: string }[] = [
  { name: 'concurrency_limit', label: 'Jobs running at once', hint: 'Leave empty for no limit.' },
  { name: 'default_timeout_seconds', label: 'Timeout in seconds' },
  { name: 'max_retries', label: 'Retries' },
  { name: 'retry_initial_delay_seconds', label: 'Longest wait before the first retry, in seconds' },
  { name: 'retry_multiplier', label: 'Each further wait is longer by a factor of' },
  { name: 'retry_max_delay_seconds', label: 'No wait is longer than, in seconds' },
]

type EditProps = { applicationId: string; queue: Queue; onClose: () => void }

function EditQueue({ applicationId, queue, onClose }: EditProps) {
  async function save(data: FormData) {
    // Against what the form opened with. So a change that someone else made meanwhile stays,
    // unless the same field was edited here.
    const changed = SETTINGS.map(({ name }) => [name, readNumber(data, name)] as const).filter(
      ([name, value]) => value !== queue[name],
    )
    if (!changed.length) return
    const body = Object.fromEntries(changed)
    await change(applicationId, 'queues', queue.name, { method: 'PATCH', body })
  }

  return (
    <FormDialog title={`Edit ${queue.name}`} submitLabel="Save" onSubmit={save} onClose={onClose}>
      {(errorOf) => (
        <>
          {SETTINGS.map(({ name, label, hint }) => (
            <Field
              key={name}
              name={name}
              label={label}
              hint={hint}
              inputMode="decimal"
              autoComplete="off"
              defaultValue={queue[name] ?? ''}
              error={errorOf(name)}
            />
          ))}
          <p className="text-small text-muted">
            Jobs that were already submitted keep their timeout and retries.
          </p>
        </>
      )}
    </FormDialog>
  )
}
