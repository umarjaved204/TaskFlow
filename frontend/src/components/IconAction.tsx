import type { LucideIcon } from 'lucide-react'
import { Button } from './Button'

type Props = { icon: LucideIcon; label: string; onClick: () => void }

/** For the actions of a table row, which has no room for words. The label names the row too. */
export function IconAction({ icon: Icon, label, onClick }: Props) {
  return (
    <Button variant="ghost" icon aria-label={label} title={label} onClick={onClick}>
      <Icon aria-hidden className="size-[18px]" />
    </Button>
  )
}
