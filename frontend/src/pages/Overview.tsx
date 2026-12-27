import { useQuery } from '@tanstack/react-query'
import { CircleCheck, CircleX } from 'lucide-react'
import { readinessQuery } from '../api'
import { PageHeader } from '../components/PageHeader'
import { Loaded } from '../components/states'

export function Overview() {
  const readiness = useQuery(readinessQuery)
  return (
    <>
      <PageHeader title="Overview">Metrics for every application will follow here.</PageHeader>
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
              up={redis === 'up'}
              whenUp="Hands waiting jobs to workers."
              whenDown="Jobs are still accepted. They start once it is back."
            />
          </div>
        )}
      </Loaded>
    </>
  )
}

type ServiceProps = { name: string; up: boolean; whenUp: string; whenDown: string }

function Service({ name, up, whenUp, whenDown }: ServiceProps) {
  const Icon = up ? CircleCheck : CircleX
  return (
    <section className="rounded-card border border-border p-6">
      <h2 className="text-card">{name}</h2>
      <p
        className={`mt-3 flex items-center gap-2 font-display text-section font-semibold ${
          up ? 'text-success' : 'text-failed'
        }`}
      >
        <Icon aria-hidden className="size-5" />
        {up ? 'Up' : 'Down'}
      </p>
      <p className="mt-1 text-muted">{up ? whenUp : whenDown}</p>
    </section>
  )
}
