import {
  Ban,
  CalendarClock,
  CircleCheck,
  CircleDot,
  CircleSlash,
  CircleX,
  Clock,
  Hourglass,
  KeyRound,
  Layers,
  Pause,
  Play,
  LogOut,
  RotateCw,
  Square,
  TimerOff,
  Undo2,
  Unplug,
} from 'lucide-react'

const SUCCESS = 'bg-success-bg text-success'
const RUNNING = 'bg-running-bg text-running'
const WARNING = 'bg-warning-bg text-warning'
const FAILED = 'bg-failed-bg text-failed'
const NEUTRAL = 'bg-neutral-bg text-neutral'
const SCHEDULED = 'bg-scheduled-bg text-scheduled'

const STATES = {
  scheduled: ['Scheduled', CalendarClock, SCHEDULED],
  pending: ['Pending', Clock, NEUTRAL],
  queued: ['Queued', Layers, NEUTRAL],
  running: ['Running', Play, RUNNING],
  stopping: ['Stopping', Hourglass, WARNING],
  retrying: ['Retrying', RotateCw, WARNING],
  completed: ['Completed', CircleCheck, SUCCESS],
  failed: ['Failed', CircleX, FAILED],
  cancelled: ['Cancelled', Ban, NEUTRAL],
  active: ['Active', CircleDot, SUCCESS],
  paused: ['Paused', Pause, WARNING],
  draining: ['Draining', LogOut, WARNING],
  stopped: ['Stopped', Square, NEUTRAL],
  dead: ['Dead', Unplug, FAILED],
  disabled: ['Disabled', CircleSlash, NEUTRAL],
  expired: ['Expired', TimerOff, NEUTRAL],
  revoked: ['Revoked', KeyRound, NEUTRAL],
  released: ['Released', Undo2, NEUTRAL],
} as const

export function StatusBadge({ state }: { state: keyof typeof STATES }) {
  const [label, Icon, colours] = STATES[state]
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-label font-medium whitespace-nowrap ${colours}`}
    >
      <Icon aria-hidden className="size-3.5" />
      {label}
    </span>
  )
}
