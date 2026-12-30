import { useQuery } from '@tanstack/react-query'
import { sessionQuery } from './api'

/** Whether this is a visitor of the demo. The API refuses their changes, so do not offer any. */
export function useIsDemo(): boolean {
  return useQuery(sessionQuery).data?.read_only ?? false
}
