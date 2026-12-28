import type { UseQueryResult } from '@tanstack/react-query'
import { ChevronLeft, ChevronRight } from 'lucide-react'
import type { ReactNode } from 'react'
import { useLocation, useSearchParams } from 'react-router'
import type { Page } from '../api'
import { Button } from './Button'

/** The filters and the position of a list. They are in the address, so it can be bookmarked. */
export function useView() {
  const [params, setParams] = useSearchParams()
  const { state } = useLocation()
  return {
    params,
    cursor: params.get('cursor') ?? '',
    // The API only pages towards older rows. The browser's history entry remembers the way back.
    newer: (state?.newer ?? []) as string[],
    /** A new filter must also set the cursor to '', to start at the newest. */
    show(values: Record<string, string>, newer: string[] = []) {
      const next = new URLSearchParams(params)
      for (const [name, value] of Object.entries(values)) {
        if (value) next.set(name, value)
        else next.delete(name)
      }
      setParams(next, { state: { newer } })
    },
  }
}

type View = ReturnType<typeof useView>
type PagedQuery = UseQueryResult<Page<unknown>>

/** Use it with placeholderData: keepPreviousData, so the focus stays while the next page loads. */
export function Pager({ view, query }: { view: View; query: PagedQuery }) {
  const { cursor, newer, show } = view
  const older = query.data?.next_cursor
  if (!cursor && !older) return null
  return (
    <nav aria-label="Pages" className="mt-6 flex justify-end gap-2">
      <Button
        variant="secondary"
        disabled={!cursor}
        onClick={() => show({ cursor: newer.at(-1) ?? '' }, newer.slice(0, -1))}
      >
        <ChevronLeft aria-hidden className="size-4" />
        {/* A bookmarked page does not know the one before it. */}
        {cursor && !newer.length ? 'Newest' : 'Newer'}
      </Button>
      <Button
        variant="secondary"
        disabled={!older}
        // Not disabled while it loads, because that would take the focus away.
        aria-disabled={query.isPlaceholderData}
        onClick={() => {
          if (older && !query.isPlaceholderData) show({ cursor: older }, [...newer, cursor])
        }}
      >
        Older
        <ChevronRight aria-hidden className="size-4" />
      </Button>
    </nav>
  )
}

/** Fades the rows of the last page or filter until the new ones arrive. */
export function PageRows({
  query,
  children,
}: {
  query: Pick<PagedQuery, 'isPlaceholderData'>
  children: ReactNode
}) {
  return (
    <div aria-busy={query.isPlaceholderData} className={query.isPlaceholderData ? 'opacity-50' : ''}>
      {children}
    </div>
  )
}
