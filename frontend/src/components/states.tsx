import type { UseQueryResult } from '@tanstack/react-query'
import { CircleAlert, Clock, type LucideIcon } from 'lucide-react'
import { useState, type ReactNode } from 'react'
import { describe } from '../api'
import { Button } from './Button'

function Message({ children }: { children: ReactNode }) {
  return (
    <div className="mx-auto flex max-w-md flex-col items-center px-4 py-16 text-center">
      {children}
    </div>
  )
}

export function Skeleton() {
  return (
    <div role="status" className="space-y-4 motion-safe:animate-pulse">
      <span className="sr-only">Loading…</span>
      {['w-1/3', 'w-full', 'w-full', 'w-2/3'].map((width, index) => (
        <div key={index} className={`h-5 rounded-control bg-border ${width}`} />
      ))}
    </div>
  )
}

type EmptyProps = { icon: LucideIcon; title: string; children: ReactNode }

export function EmptyState({ icon: Icon, title, children }: EmptyProps) {
  return (
    <Message>
      <Icon aria-hidden className="size-10 text-primary" strokeWidth={1.5} />
      <h2 className="mt-4 text-section">{title}</h2>
      <div className="mt-2 text-muted">{children}</div>
    </Message>
  )
}

type ErrorProps = { children: ReactNode; onRetry: () => void }

export function ErrorState({ children, onRetry }: ErrorProps) {
  return (
    <Message>
      <CircleAlert aria-hidden className="size-10 text-failed" strokeWidth={1.5} />
      <h2 className="mt-4 text-section">Something went wrong</h2>
      <p role="alert" className="mt-2 text-muted">
        {children}
      </p>
      <Button className="mt-6" onClick={onRetry}>
        Try again
      </Button>
    </Message>
  )
}

function StaleNotice({ error, since }: { error: Error; since: number }) {
  return (
    <p
      role="status"
      className="mb-6 flex items-start gap-2 rounded-input bg-warning-bg px-4 py-3 text-warning"
    >
      <Clock aria-hidden className="mt-0.5 size-4 shrink-0" />
      <span>
        <strong>Out of date.</strong> {describe(error)} This is from{' '}
        {new Date(since).toLocaleTimeString()}.
      </span>
    </p>
  )
}

type LoadedProps<T> = {
  query: UseQueryResult<T>
  skeleton?: ReactNode
  children: (data: T) => ReactNode
}

/** The one way to show data from the API. It covers loading, errors and data that is out of date. */
export function Loaded<T>({ query, skeleton = <Skeleton />, children }: LoadedProps<T>) {
  // Each new try clears the error of a query without data. Keep it, or the page would flicker.
  const [lastError, setLastError] = useState(query.error)
  if (query.error && query.error !== lastError) setLastError(query.error)

  if (query.data !== undefined) {
    return (
      <>
        {query.error && <StaleNotice error={query.error} since={query.dataUpdatedAt} />}
        {children(query.data)}
      </>
    )
  }
  if (!lastError) return skeleton
  return <ErrorState onRetry={() => void query.refetch()}>{describe(lastError)}</ErrorState>
}
