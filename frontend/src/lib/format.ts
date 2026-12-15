const relative = new Intl.RelativeTimeFormat('en', { numeric: 'auto' })

export function timeAgo(iso: string, now = Date.now()): string {
  // Server and browser clocks drift a little; never show a past event as "in 2 seconds".
  const seconds = Math.min(Math.round((new Date(iso).getTime() - now) / 1000), 0)
  const abs = Math.abs(seconds)
  if (abs < 45) return 'just now'
  if (abs < 3600) return relative.format(Math.round(seconds / 60), 'minute')
  if (abs < 86400) return relative.format(Math.round(seconds / 3600), 'hour')
  return relative.format(Math.round(seconds / 86400), 'day')
}

export function formatDuration(minutes: number): string {
  if (minutes < 60) return `${Math.round(minutes)} min`
  if (minutes < 60 * 24) return `${+(minutes / 60).toFixed(1)} h`
  return `${+(minutes / 1440).toFixed(1)} d`
}

export function formatDate(iso: string): string {
  return new Date(iso).toLocaleString('en', { dateStyle: 'medium', timeStyle: 'short' })
}

export type SlaState = 'met' | 'breached' | 'at-risk' | 'on-track' | 'none'

export interface SlaInfo {
  state: SlaState
  /** 0..1 share of the response window already used (capped at 1). */
  used: number
  label: string
}

/** Where a ticket stands against its first-response deadline. */
export function slaInfo(
  ticket: { created_at: string; sla_due_at: string | null; first_response_at: string | null; sla_breached: boolean },
  now = Date.now(),
): SlaInfo {
  if (!ticket.sla_due_at) return { state: 'none', used: 0, label: 'No SLA' }
  const start = new Date(ticket.created_at).getTime()
  const due = new Date(ticket.sla_due_at).getTime()
  const window = Math.max(due - start, 1)
  if (ticket.first_response_at) {
    const answered = new Date(ticket.first_response_at).getTime()
    const used = Math.min((answered - start) / window, 1)
    return answered <= due
      ? { state: 'met', used, label: `Answered in ${formatDuration((answered - start) / 60000)}` }
      : { state: 'breached', used: 1, label: 'Answered late' }
  }
  if (ticket.sla_breached || now > due) {
    return { state: 'breached', used: 1, label: `Overdue by ${formatDuration((now - due) / 60000)}` }
  }
  const used = (now - start) / window
  return {
    state: used >= 0.75 ? 'at-risk' : 'on-track',
    used,
    label: `${formatDuration((due - now) / 60000)} left`,
  }
}
