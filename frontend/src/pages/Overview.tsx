import { useQuery } from '@tanstack/react-query'
import { CircleCheck, CircleHelp, CircleX } from 'lucide-react'
import { overviewQuery, readinessQuery } from '../api'
import { PageHeader } from '../components/PageHeader'
import { StatTile } from '../components/StatTile'
import { Loaded } from '../components/states'
import { StatusBadge } from '../components/StatusBadge'
import { failureRate, formatCount } from '../format'

const UNFINISHED = ['scheduled', 'pending', 'queued', 'running', 'retrying'] as const

export function Overview() {
  const overview = useQuery(overviewQuery)
  const readiness = useQuery(readinessQuery)
  return (
    <>
      <PageHeader title="Overview">Every application, right now.</PageHeader>
      <Loaded query={overview}>
        {({ unfinished, workers, busy, slots, ...ended }) => (
          <>
            <dl className="grid grid-cols-2 gap-4 lg:grid-cols-4 lg:gap-6">
              <StatTile label="Live workers" value={formatCount(workers)}>
                {workers ? 'Seen in the last 30 seconds' : 'No jobs run until one starts'}
              </StatTile>
              <StatTile label="Busy slots" value={`${formatCount(busy)} of ${formatCount(slots)}`}>
                Each slot runs one job at a time
              </StatTile>
              <StatTile label="Completed runs" value={formatCount(ended.completed)}>
                In the last hour
              </StatTile>
              <StatTile label="Failed runs" value={formatCount(ended.failed)}>
                In the last hour. Failure rate: {failureRate(ended)}
              </StatTile>
            </dl>
            <h2 className="mt-8 mb-3 text-section">Unfinished jobs</h2>
            <dl className="grid grid-cols-2 gap-x-4 border-y border-border sm:grid-cols-3 lg:grid-cols-5">
              {UNFINISHED.map((state) => (
                <div key={state} className="py-4">
                  <dt>
                    <StatusBadge state={state} />
                  </dt>
                  <dd className="mt-2 font-display text-section font-semibold">
                    {formatCount(unfinished[state])}
                  </dd>
                </div>
              ))}
            </dl>
          </>
        )}
      </Loaded>
      <h2 className="mt-8 mb-3 text-section">Services</h2>
      <Loaded query={readiness}>
        {({ postgres, redis }) => (
          <div className="grid gap-4 sm:grid-cols-2 lg:gap-6">
            <Service
              name="Postgres"
              up={postgres === 'up'}
              whenUp="Stores every job and result."
              whenDown="The API cannot accept or show jobs until it is back."
            />
            <Service
              name="Redis"
              up={redis === null ? null : redis === 'up'}
              whenUp="Hands waiting jobs to workers."
              whenDown="Jobs are still accepted. They start once it is back."
            />
          </div>
        )}
      </Loaded>
    </>
  )
}

type ServiceProps = { name: string; up: boolean | null; whenUp: string; whenDown: string }

function Service({ name, up, whenUp, whenDown }: ServiceProps) {
  const Icon = up ? CircleCheck : up === null ? CircleHelp : CircleX
  return (
    <section className="rounded-card border border-border p-6">
      <h3 className="text-card">{name}</h3>
      <p
        className={`mt-3 flex items-center gap-2 font-display text-section font-semibold ${
          up ? 'text-success' : up === null ? 'text-neutral' : 'text-failed'
        }`}
      >
        <Icon aria-hidden className="size-5" />
        {up ? 'Up' : up === null ? 'Unknown' : 'Down'}
      </p>
      <p className="mt-1 text-muted">{up ? whenUp : up === null ? 'It cannot be checked while Postgres is down.' : whenDown}</p>
    </section>
  )
}
