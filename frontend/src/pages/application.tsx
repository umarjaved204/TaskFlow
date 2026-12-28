import { useQuery } from '@tanstack/react-query'
import { AppWindow, CircleSlash } from 'lucide-react'
import { Navigate, Outlet, useOutletContext, useParams } from 'react-router'
import { applicationsQuery } from '../api'
import { PageHeader } from '../components/PageHeader'
import type { ShellContext } from '../components/Shell'
import { EmptyState, Loaded } from '../components/states'

/** Around every screen of one application. */
export function ApplicationScreen() {
  const applications = useQuery(applicationsQuery)
  const { applicationId } = useParams()
  return (
    <Loaded query={applications}>
      {(found) => {
        const application = found.find(({ id }) => id === applicationId)
        if (!application) {
          return (
            <PageHeader title="Application not found">
              Check the address, or choose an application above.
            </PageHeader>
          )
        }
        return (
          <>
            {application.disabled_at && (
              <p className="mb-6 flex items-start gap-2 rounded-input bg-neutral-bg px-4 py-3 text-neutral">
                <CircleSlash aria-hidden className="mt-0.5 size-4 shrink-0" />
                <span>
                  <strong>This application is disabled.</strong> Its API keys are refused, its
                  waiting jobs are held and its schedules do not fire.
                </span>
              </p>
            )}
            {/* The key keeps one application's data and dialogs from showing under another. */}
            <Outlet key={applicationId} />
          </>
        )
      }}
    </Loaded>
  )
}

/** /jobs and the like open that screen for the application that is chosen. */
export function ChosenApplication({ screen, title }: { screen: string; title: string }) {
  const applications = useQuery(applicationsQuery)
  const { application } = useOutletContext<ShellContext>()
  return (
    <Loaded query={applications}>
      {() =>
        application ? (
          <Navigate replace to={`/applications/${application.id}/${screen}`} />
        ) : (
          <>
            <PageHeader title={title} />
            <EmptyState icon={AppWindow} title="No applications yet">
              <p>Queues, jobs and schedules belong to an application. Create the first one with:</p>
              <code className="mt-4 block rounded-input bg-surface-muted px-3 py-2 text-left font-mono text-code break-words text-text">
                docker compose exec api python -m taskflow.admin create-app shop
              </code>
            </EmptyState>
          </>
        )
      }
    </Loaded>
  )
}
