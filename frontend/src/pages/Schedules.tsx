import { useQuery } from '@tanstack/react-query'
import { CalendarClock, Pause, Play, Trash2 } from 'lucide-react'
import { useState } from 'react'
import { useParams } from 'react-router'
import { change, schedulesQuery, type Schedule } from '../api'
import { ConfirmDialog } from '../components/ConfirmDialog'
import { DataTable, type Column } from '../components/DataTable'
import { IconAction } from '../components/IconAction'
import { PageHeader } from '../components/PageHeader'
import { EmptyState, Loaded } from '../components/states'
import { StatusBadge } from '../components/StatusBadge'
import { formatTime, formatTimeIn } from '../format'

const DIALOGS = {
  pause: {
    confirmLabel: 'Pause schedule',
    danger: true,
    text: 'It creates no more jobs until you resume it. The jobs that exist still run.',
  },
  resume: {
    confirmLabel: 'Resume schedule',
    danger: false,
    text: 'It carries on from now. Runs that were missed while it was paused are not made up.',
  },
  delete: {
    confirmLabel: 'Delete schedule',
    danger: true,
    text: 'It creates no more jobs, and this cannot be undone. The jobs it has created stay, and those that are waiting still run.',
  },
}
type Action = keyof typeof DIALOGS

export function Schedules() {
  const { applicationId = '' } = useParams()
  const schedules = useQuery(schedulesQuery(applicationId))
  const [asking, setAsking] = useState<{ action: Action; name: string }>()

  const columns: Column<Schedule>[] = [
    {
      label: 'Schedule',
      cell: ({ name, cron, timezone, paused_at }) => (
        <>
          <span title={name} className="block max-w-28 truncate font-medium md:max-w-48">
            {name}
          </span>
          <span className="block py-1 text-small text-muted md:hidden">
            <span className="font-mono text-code">{cron}</span>
            <br />
            {timezone}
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
    {
      label: 'Cron',
      cell: ({ cron, timezone }) => (
        <>
          <span className="block font-mono text-code whitespace-nowrap">{cron}</span>
          <span className="block text-small text-muted">{timezone}</span>
        </>
      ),
      wide: true,
    },
    { label: 'Next run', cell: (schedule) => <NextRun schedule={schedule} /> },
    {
      label: 'Creates',
      cell: ({ task, queue }) => (
        <>
          <span title={task} className="block max-w-48 truncate">
            {task}
          </span>
          <span title={queue} className="block max-w-48 truncate text-small text-muted">
            in {queue}
          </span>
        </>
      ),
      wide: true,
    },
    {
      label: 'Actions',
      pinned: true,
      cell: ({ name, paused_at }) => (
        <div className="flex">
          {paused_at ? (
            <IconAction
              icon={Play}
              label={`Resume ${name}`}
              onClick={() => setAsking({ action: 'resume', name })}
            />
          ) : (
            <IconAction
              icon={Pause}
              label={`Pause ${name}`}
              onClick={() => setAsking({ action: 'pause', name })}
            />
          )}
          <IconAction
            icon={Trash2}
            label={`Delete ${name}`}
            onClick={() => setAsking({ action: 'delete', name })}
          />
        </div>
      ),
    },
  ]

  function confirm({ action, name }: { action: Action; name: string }) {
    return action === 'delete'
      ? change(applicationId, 'schedules', name, { method: 'DELETE' })
      : change(applicationId, 'schedules', `${name}/${action}`)
  }

  return (
    <>
      <PageHeader title="Schedules">Each one creates a job whenever it is due.</PageHeader>
      <Loaded query={schedules}>
        {({ items }) =>
          items.length ? (
            <DataTable
              label="Schedules"
              columns={columns}
              rows={items}
              rowKey={({ name }) => name}
            />
          ) : (
            <EmptyState icon={CalendarClock} title="No schedules yet">
              <p>
                A client creates them with <code className="font-mono">POST /api/v1/schedules</code>
                .
              </p>
            </EmptyState>
          )
        }
      </Loaded>
      {asking && (
        <ConfirmDialog
          title={`${asking.action[0]?.toUpperCase()}${asking.action.slice(1)} ${asking.name}?`}
          confirmLabel={DIALOGS[asking.action].confirmLabel}
          danger={DIALOGS[asking.action].danger}
          onConfirm={() => confirm(asking)}
          onClose={() => setAsking(undefined)}
        >
          <p>{DIALOGS[asking.action].text}</p>
        </ConfirmDialog>
      )}
    </>
  )
}

function NextRun({ schedule: { next_run_at, timezone } }: { schedule: Schedule }) {
  if (!next_run_at) return <span className="text-muted">None while paused</span>
  const yours = formatTime(next_run_at)
  const theirs = formatTimeIn(next_run_at, timezone)
  return (
    <time dateTime={next_run_at} className="tabular-nums md:whitespace-nowrap">
      {theirs ?? yours}
      {theirs !== yours && (
        <span className="block text-small text-muted">
          {theirs ? `${yours} your time` : 'your time'}
        </span>
      )}
    </time>
  )
}
