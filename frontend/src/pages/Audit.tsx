import { useInfiniteQuery } from '@tanstack/react-query'
import { Button, EmptyState, PageHeader, Spinner } from '../components/ui'
import { api } from '../lib/api'
import { formatDate } from '../lib/format'
import { useMemberNames } from '../lib/hooks'
import type { AuditEvent, Page } from '../lib/types'

function describe(e: AuditEvent): string {
  const target = e.target_type === 'ticket' ? `ticket #${e.target_id}` : (e.target_type ?? '')
  const verb = e.action.split('.').slice(1).join(' ').replaceAll('_', ' ')
  const changes = Object.entries(e.data)
    .filter(([, v]) => v && typeof v === 'object' && 'to' in (v as object))
    .map(([k, v]) => `${k} to ${(v as { to: unknown }).to ?? 'none'}`)
  return [verb, target, changes.length ? `(${changes.join(', ')})` : ''].filter(Boolean).join(' ')
}

export function AuditPage() {
  const nameOf = useMemberNames()
  const events = useInfiniteQuery({
    queryKey: ['audit'],
    queryFn: ({ pageParam }) => api<Page<AuditEvent>>(`/audit-events?limit=50${pageParam ? `&cursor=${pageParam}` : ''}`),
    initialPageParam: '',
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  })
  const rows = events.data?.pages.flatMap((p) => p.items) ?? []
  return (
    <>
      <PageHeader title="Activity log" description="Every change to tickets, the team, settings and billing. Entries cannot be edited." />
      <div className="rounded-lg border border-line bg-surface">
        {events.isLoading ? (
          <Spinner />
        ) : rows.length === 0 ? (
          <EmptyState title="No activity yet" />
        ) : (
          <ul className="divide-y divide-line">
            {rows.map((e) => (
              <li key={e.id} className="flex flex-wrap justify-between gap-2 px-5 py-3 text-sm">
                <span>
                  <strong className="font-semibold">
                    {e.actor_user_id ? nameOf(e.actor_user_id) : e.actor_api_key_id ? 'API key' : 'System'}
                  </strong>{' '}
                  {describe(e)}
                </span>
                <time className="text-muted" dateTime={e.created_at}>
                  {formatDate(e.created_at)}
                </time>
              </li>
            ))}
          </ul>
        )}
      </div>
      {events.hasNextPage && (
        <div className="mt-4 text-center">
          <Button variant="secondary" onClick={() => events.fetchNextPage()}>
            Load older
          </Button>
        </div>
      )}
    </>
  )
}
