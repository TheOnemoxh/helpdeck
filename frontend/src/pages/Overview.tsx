import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router'
import { SlaBar } from '../components/SlaBar'
import { EmptyState, PageHeader, Panel, PriorityLabel, Spinner } from '../components/ui'
import { api } from '../lib/api'
import { useAuth } from '../lib/auth-context'
import { formatDuration, slaInfo } from '../lib/format'
import { useMemberNames, useNow } from '../lib/hooks'
import type { Page, Ticket, TicketStats } from '../lib/types'

function Stat({ label, value, tone }: { label: string; value: string | number; tone?: string }) {
  return (
    <div className="border-l-2 border-line pl-4">
      <p className={`text-2xl font-bold ${tone ?? ''}`}>{value}</p>
      <p className="text-sm text-muted">{label}</p>
    </div>
  )
}

export function OverviewPage() {
  const { me } = useAuth()
  const now = useNow()
  const nameOf = useMemberNames()
  const stats = useQuery({ queryKey: ['tickets', 'stats'], queryFn: () => api<TicketStats>('/tickets/stats') })
  const open = useQuery({
    queryKey: ['tickets', 'awaiting-reply'],
    queryFn: () => api<Page<Ticket>>('/tickets?status=open&limit=100'),
  })

  // Tickets still waiting for a first reply, most urgent deadline first.
  const waiting = (open.data?.items ?? [])
    .filter((t) => !t.first_response_at && t.sla_due_at)
    .sort((a, b) => new Date(a.sla_due_at!).getTime() - new Date(b.sla_due_at!).getTime())
  const atRisk = waiting.filter((t) => ['at-risk', 'breached'].includes(slaInfo(t, now).state)).length

  return (
    <>
      <PageHeader
        title={`Good to see you, ${me?.user.name.split(' ')[0] ?? ''}`}
        description={
          waiting.length
            ? `${waiting.length} tickets are waiting for a first reply; ${atRisk} of them are close to or past their target.`
            : 'Every ticket has had a first reply.'
        }
      />
      {stats.data && (
        <div className="mb-8 grid grid-cols-2 gap-6 sm:grid-cols-5">
          <Stat label="Open" value={stats.data.open} />
          <Stat label="Waiting on customer" value={stats.data.pending} />
          <Stat label="Past response target" value={stats.data.breached_open} tone={stats.data.breached_open ? 'text-breach' : ''} />
          <Stat label="Unassigned" value={stats.data.unassigned_open} />
          <Stat
            label={`Average first reply, last ${stats.data.avg_window_days} days`}
            value={stats.data.avg_first_response_minutes == null ? 'None yet' : formatDuration(stats.data.avg_first_response_minutes)}
          />
        </div>
      )}
      <Panel title="Waiting for a first reply">
        {open.isLoading ? (
          <Spinner />
        ) : waiting.length === 0 ? (
          <EmptyState title="Nothing waiting">New tickets appear here, ordered by how soon they need an answer.</EmptyState>
        ) : (
          <ol className="-my-2 divide-y divide-line">
            {waiting.slice(0, 12).map((t) => (
              <li key={t.id} className="grid grid-cols-[1fr_auto] items-center gap-x-6 gap-y-2 py-3 sm:grid-cols-[1fr_8rem_12rem]">
                <Link to={`/tickets/${t.number}`} className="min-w-0 hover:text-signal">
                  <p className="truncate font-medium">
                    <span className="text-muted">#{t.number}</span> {t.subject}
                  </p>
                  <p className="truncate text-sm text-muted">{nameOf(t.assignee_id)}</p>
                </Link>
                <span className="hidden sm:block">
                  <PriorityLabel priority={t.priority} />
                </span>
                <SlaBar ticket={t} now={now} wide />
              </li>
            ))}
          </ol>
        )}
      </Panel>
    </>
  )
}
