import clsx from 'clsx'
import { slaInfo, type SlaState } from '../lib/format'
import type { Ticket } from '../lib/types'

const fill: Record<SlaState, string> = {
  met: 'bg-ok',
  'on-track': 'bg-signal',
  'at-risk': 'bg-risk',
  breached: 'bg-breach',
  none: 'bg-line',
}

const text: Record<SlaState, string> = {
  met: 'text-ok',
  'on-track': 'text-muted',
  'at-risk': 'text-risk',
  breached: 'text-breach',
  none: 'text-muted',
}

/** The response clock: how much of the first-response window a ticket has used. */
export function SlaBar({ ticket, now, wide = false }: { ticket: Ticket; now?: number; wide?: boolean }) {
  const sla = slaInfo(ticket, now)
  return (
    <div className={clsx('min-w-0', wide ? 'w-full' : 'w-40')}>
      <div
        className="h-1.5 overflow-hidden rounded-full bg-canvas ring-1 ring-line ring-inset"
        role="meter"
        aria-label="First-response SLA used"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={Math.round(sla.used * 100)}
      >
        <div className={clsx('h-full rounded-full', fill[sla.state])} style={{ width: `${Math.max(sla.used * 100, 3)}%` }} />
      </div>
      <p className={clsx('mt-1 truncate text-xs font-medium', text[sla.state])}>{sla.label}</p>
    </div>
  )
}
