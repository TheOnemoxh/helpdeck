import { useInfiniteQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { Link, useSearchParams } from 'react-router'
import { NewTicketDialog } from '../components/NewTicketDialog'
import { SlaBar } from '../components/SlaBar'
import { Button, EmptyState, ErrorText, Input, PageHeader, PriorityLabel, Select, Spinner, StatusBadge } from '../components/ui'
import { api } from '../lib/api'
import { useAuth } from '../lib/auth-context'
import { timeAgo } from '../lib/format'
import { useMemberNames, useNow } from '../lib/hooks'
import type { Page, Ticket } from '../lib/types'

const FILTERS = ['status', 'priority', 'assignee_id', 'breached', 'q'] as const

export function TicketsPage() {
  const { can, me } = useAuth()
  const [params, setParams] = useSearchParams()
  const [creating, setCreating] = useState(false)
  const [search, setSearch] = useState(params.get('q') ?? '')
  const now = useNow()
  const nameOf = useMemberNames()

  const query = new URLSearchParams()
  for (const key of FILTERS) {
    const value = params.get(key)
    if (value) query.set(key, value)
  }
  const tickets = useInfiniteQuery({
    queryKey: ['tickets', 'list', query.toString()],
    queryFn: ({ pageParam }) => {
      const q = new URLSearchParams(query)
      if (pageParam) q.set('cursor', pageParam)
      return api<Page<Ticket>>(`/tickets?${q.toString()}`)
    },
    initialPageParam: '',
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  })

  const setFilter = (key: string, value: string) => {
    const next = new URLSearchParams(params)
    if (value) next.set(key, value)
    else next.delete(key)
    setParams(next)
  }
  const rows = tickets.data?.pages.flatMap((p) => p.items) ?? []

  return (
    <>
      <PageHeader
        title="Tickets"
        actions={can('ticket:write') && <Button onClick={() => setCreating(true)}>New ticket</Button>}
      />
      <div className="mb-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-[1fr_repeat(3,10rem)_auto] lg:items-center">
        <form
          className="sm:col-span-2 lg:col-span-1"
          role="search"
          onSubmit={(e) => {
            e.preventDefault()
            setFilter('q', search)
          }}
        >
          <Input aria-label="Search tickets" placeholder="Search subject and description" value={search} onChange={(e) => setSearch(e.target.value)} />
        </form>
        <Select aria-label="Status" value={params.get('status') ?? ''} onChange={(e) => setFilter('status', e.target.value)}>
          <option value="">Any status</option>
          <option value="open">Open</option>
          <option value="pending">Pending</option>
          <option value="resolved">Resolved</option>
          <option value="closed">Closed</option>
        </Select>
        <Select aria-label="Priority" value={params.get('priority') ?? ''} onChange={(e) => setFilter('priority', e.target.value)}>
          <option value="">Any priority</option>
          <option value="urgent">Urgent</option>
          <option value="high">High</option>
          <option value="normal">Normal</option>
          <option value="low">Low</option>
        </Select>
        <Select aria-label="Assignee" value={params.get('assignee_id') ?? ''} onChange={(e) => setFilter('assignee_id', e.target.value)}>
          <option value="">Anyone</option>
          {me && <option value={me.user.id}>Assigned to me</option>}
          <option value="none">Unassigned</option>
        </Select>
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={params.get('breached') === 'true'} onChange={(e) => setFilter('breached', e.target.checked ? 'true' : '')} />
          Past response target
        </label>
      </div>

      <div className="overflow-x-auto rounded-lg border border-line bg-surface">
        {tickets.isLoading ? (
          <Spinner />
        ) : tickets.error ? (
          <div className="p-4">
            <ErrorText error={tickets.error} />
          </div>
        ) : rows.length === 0 ? (
          <EmptyState title={params.size ? 'No tickets match these filters' : 'No tickets yet'}>
            {params.size ? 'Clear a filter to see more.' : 'Create the first one, or send tickets in through the API.'}
          </EmptyState>
        ) : (
          <table className="w-full min-w-[760px] text-left text-sm">
            <thead className="border-b border-line text-muted">
              <tr>
                <th className="px-4 py-2.5 font-medium">Ticket</th>
                <th className="px-4 py-2.5 font-medium">Priority</th>
                <th className="px-4 py-2.5 font-medium">Status</th>
                <th className="px-4 py-2.5 font-medium">First reply</th>
                <th className="px-4 py-2.5 font-medium">Created</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {rows.map((t) => (
                <tr key={t.id} className="hover:bg-canvas/60">
                  <td className="max-w-md px-4 py-3">
                    <Link to={`/tickets/${t.number}`} className="block font-medium hover:text-signal">
                      <span className="text-muted">#{t.number}</span> {t.subject}
                    </Link>
                    <span className="text-muted">
                      {t.requester_email}, {nameOf(t.assignee_id)}
                    </span>
                  </td>
                  <td className="px-4 py-3">
                    <PriorityLabel priority={t.priority} />
                  </td>
                  <td className="px-4 py-3">
                    <StatusBadge status={t.status} />
                  </td>
                  <td className="px-4 py-3">
                    <SlaBar ticket={t} now={now} />
                  </td>
                  <td className="px-4 py-3 whitespace-nowrap text-muted">{timeAgo(t.created_at, now)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
      {tickets.hasNextPage && (
        <div className="mt-4 text-center">
          <Button variant="secondary" onClick={() => tickets.fetchNextPage()} disabled={tickets.isFetchingNextPage}>
            Load more
          </Button>
        </div>
      )}
      <NewTicketDialog open={creating} onClose={() => setCreating(false)} />
    </>
  )
}
