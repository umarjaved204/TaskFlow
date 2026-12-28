import { useQuery } from '@tanstack/react-query'
import { Construction, SearchX } from 'lucide-react'
import type { ReactNode } from 'react'
import { Link, type RouteObject } from 'react-router'
import { sessionQuery } from './api'
import { PageHeader } from './components/PageHeader'
import { Shell } from './components/Shell'
import { EmptyState, ErrorState, Loaded } from './components/states'
import { ApplicationPage, Applications } from './pages/Applications'
import { ApplicationScreen, ChosenApplication } from './pages/application'
import { Overview } from './pages/Overview'
import { AuditLog } from './pages/AuditLog'
import { JobPage } from './pages/Job'
import { FailedJobs, Jobs } from './pages/jobs'
import { Queues } from './pages/Queues'
import { Schedules } from './pages/Schedules'
import { SignIn } from './pages/SignIn'
import { Workers } from './pages/Workers'
import { APPLICATION_SCREENS, GLOBAL_SCREENS } from './screens'

function Root() {
  const session = useQuery(sessionQuery)
  if (session.data) return <Shell />
  if (session.data === null) return <SignIn />
  return (
    <main className="mx-auto max-w-3xl p-8">
      <Loaded query={session}>{() => null}</Loaded>
    </main>
  )
}

function Crash() {
  return <ErrorState onRetry={() => location.reload()}>This page has crashed.</ErrorState>
}

function NotBuilt({ title }: { title: string }) {
  return (
    <>
      <PageHeader title={title} />
      <EmptyState icon={Construction} title="Not built yet">
        <p>This screen comes in a later milestone.</p>
      </EmptyState>
    </>
  )
}

function NotFound() {
  return (
    <>
      <PageHeader title="Page not found" />
      <EmptyState icon={SearchX} title="Nothing is at this address">
        <Link to="/" className="font-medium text-primary underline">
          Go to the overview
        </Link>
      </EmptyState>
    </>
  )
}

const BUILT: Record<string, ReactNode> = {
  jobs: <Jobs />,
  failed: <FailedJobs />,
  queues: <Queues />,
  schedules: <Schedules />,
  '/applications': <Applications />,
  '/workers': <Workers />,
  '/audit': <AuditLog />,
}

export const routes: RouteObject[] = [
  {
    element: <Root />,
    errorElement: <Crash />,
    children: [
      {
        // Inside the shell, so that the navigation survives a screen that crashes.
        errorElement: <Crash />,
        children: [
          { index: true, element: <Overview /> },
          ...GLOBAL_SCREENS.slice(1).map(({ path, label }) => ({
            path,
            element: BUILT[path] ?? <NotBuilt title={label} />,
          })),
          {
            path: 'applications/:applicationId',
            element: <ApplicationScreen />,
            children: [
              { index: true, element: <ApplicationPage /> },
              ...APPLICATION_SCREENS.map(({ path, label }) => ({
                path,
                element: BUILT[path] ?? <NotBuilt title={label} />,
              })),
              { path: 'jobs/:jobId', element: <JobPage /> },
            ],
          },
          ...APPLICATION_SCREENS.map(({ path, label }) => ({
            path,
            element: <ChosenApplication screen={path} title={label} />,
          })),
          { path: '*', element: <NotFound /> },
        ],
      },
    ],
  },
]
