import {
  Activity,
  AppWindow,
  CalendarClock,
  ChartLine,
  CircleX,
  LayoutDashboard,
  Layers,
  ListChecks,
  ScrollText,
} from 'lucide-react'

/** Screens that cover every application. */
export const GLOBAL_SCREENS = [
  { path: '/', label: 'Overview', icon: LayoutDashboard },
  { path: '/analytics', label: 'Analytics', icon: ChartLine },
  { path: '/workers', label: 'Workers', icon: Activity },
  { path: '/applications', label: 'Applications', icon: AppWindow },
  { path: '/audit', label: 'Audit log', icon: ScrollText },
]

/** Screens of one application, at /applications/:applicationId/... */
export const APPLICATION_SCREENS = [
  { path: 'jobs', label: 'Jobs', icon: ListChecks },
  { path: 'failed', label: 'Failed jobs', icon: CircleX },
  { path: 'queues', label: 'Queues', icon: Layers },
  { path: 'schedules', label: 'Schedules', icon: CalendarClock },
]
