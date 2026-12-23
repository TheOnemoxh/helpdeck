import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import clsx from 'clsx'
import { useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router'
import { SlaBar } from '../components/SlaBar'
import { Button, ErrorText, Field, PriorityLabel, Select, Spinner, StatusBadge, Textarea } from '../components/ui'
import { api, del, patch, post } from '../lib/api'
import { useAuth } from '../lib/auth-context'
import { formatDate, timeAgo } from '../lib/format'
import { useMemberNames, useMembers, useNow } from '../lib/hooks'
import type { Comment, Ticket, TicketPriority, TicketStatus } from '../lib/types'

const NEXT_STATUSES: Record<TicketStatus, TicketStatus[]> = {
  open: ['pending', 'resolved', 'closed'],
  pending: ['open', 'resolved', 'closed'],
  resolved: ['open', 'closed'],
  closed: ['open'],
}

export function TicketDetailPage() {
  const { number } = useParams()
  const { can } = useAuth()
  const now = useNow()
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const nameOf = useMemberNames()
  const { data: members } = useMembers()
  const [reply, setReply] = useState('')
  const [internal, setInternal] = useState(false)

  const ticket = useQuery({ queryKey: ['tickets', 'one', number], queryFn: () => api<Ticket>(`/tickets/${number}`) })
  const comments = useQuery({
    queryKey: ['tickets', 'comments', number],
    queryFn: () => api<Comment[]>(`/tickets/${number}/comments`),
  })
  const refresh = () => queryClient.invalidateQueries({ queryKey: ['tickets'] })

  const update = useMutation({
    mutationFn: (changes: Partial<Ticket>) => patch<Ticket>(`/tickets/${number}`, changes),
    onSuccess: refresh,
  })
  const comment = useMutation({
    mutationFn: () => post<Comment>(`/tickets/${number}/comments`, { body: reply, internal }),
    onSuccess: async () => {
      setReply('')
      await refresh()
    },
  })
  const remove = useMutation({
    mutationFn: () => del(`/tickets/${number}`),
    onSuccess: async () => {
      await refresh()
      navigate('/tickets')
    },
  })

  if (ticket.isLoading) return <Spinner />
  if (ticket.error || !ticket.data) return <ErrorText error={ticket.error} />
  const t = ticket.data
  const editable = can('ticket:write')

  return (
    <div className="grid gap-8 lg:grid-cols-[1fr_18rem]">
      <div className="min-w-0">
        <Link to="/tickets" className="text-sm font-medium text-muted hover:text-ink">
          Tickets
        </Link>
        <h1 className="mt-2 text-2xl font-bold tracking-tight">
          <span className="text-muted">#{t.number}</span> {t.subject}
        </h1>
        <p className="mt-1 text-sm text-muted">
          From {t.requester_email}, {timeAgo(t.created_at, now)}
        </p>

        <ol className="mt-8 space-y-4">
          <li className="rounded-lg border border-line bg-surface p-5">
            <p className="mb-2 text-sm font-semibold">{t.requester_email}</p>
            <p className="whitespace-pre-wrap">{t.description || 'No description.'}</p>
          </li>
          {comments.data?.map((c) => (
            <li
              key={c.id}
              className={clsx('rounded-lg border p-5', c.internal ? 'border-risk/30 bg-amber-50/60' : 'border-line bg-surface')}
            >
              <p className="mb-2 flex justify-between gap-4 text-sm">
                <span className="font-semibold">
                  {c.author_type === 'requester'
                    ? `${t.requester_email} (customer)`
                    : c.author_type === 'integration'
                      ? 'Integration (API key)'
                      : nameOf(c.author_id)}
                  {c.internal && <span className="ml-2 font-normal text-risk">Internal note</span>}
                </span>
                <time className="text-muted" dateTime={c.created_at} title={formatDate(c.created_at)}>
                  {timeAgo(c.created_at, now)}
                </time>
              </p>
              <p className="whitespace-pre-wrap">{c.body}</p>
            </li>
          ))}
        </ol>

        {editable && (
          <form
            className="mt-6 space-y-3"
            onSubmit={(e) => {
              e.preventDefault()
              comment.mutate()
            }}
          >
            <Field
              label={internal ? 'Internal note (only your team sees this)' : `Reply to ${t.requester_email}`}
              hint={internal ? undefined : 'Sent to the customer by e-mail.'}
            >
              <Textarea required value={reply} onChange={(e) => setReply(e.target.value)} />
            </Field>
            <ErrorText error={comment.error} />
            <div className="flex items-center justify-between">
              <label className="flex items-center gap-2 text-sm">
                <input type="checkbox" checked={internal} onChange={(e) => setInternal(e.target.checked)} />
                Internal note
              </label>
              <Button type="submit" disabled={comment.isPending}>
                {internal ? 'Add note' : 'Send reply'}
              </Button>
            </div>
          </form>
        )}
      </div>

      <aside className="space-y-6 lg:pt-10">
        <section className="space-y-4 rounded-lg border border-line bg-surface p-5">
          <div>
            <p className="mb-2 text-sm font-medium text-muted">First reply target</p>
            <SlaBar ticket={t} now={now} wide />
            {t.sla_due_at && <p className="mt-1 text-xs text-muted">Due {formatDate(t.sla_due_at)}</p>}
          </div>
          {editable ? (
            <>
              <Field label="Status">
                <Select value={t.status} onChange={(e) => update.mutate({ status: e.target.value as TicketStatus })}>
                  {[t.status, ...NEXT_STATUSES[t.status]].map((s) => (
                    <option key={s} value={s} className="capitalize">
                      {s[0].toUpperCase() + s.slice(1)}
                    </option>
                  ))}
                </Select>
              </Field>
              <Field label="Priority">
                <Select value={t.priority} onChange={(e) => update.mutate({ priority: e.target.value as TicketPriority })}>
                  {(['urgent', 'high', 'normal', 'low'] as const).map((p) => (
                    <option key={p} value={p}>
                      {p[0].toUpperCase() + p.slice(1)}
                    </option>
                  ))}
                </Select>
              </Field>
              <Field label="Assignee">
                <Select value={t.assignee_id ?? ''} onChange={(e) => update.mutate({ assignee_id: e.target.value || null })}>
                  <option value="">Unassigned</option>
                  {members
                    ?.filter((m) => m.role !== 'viewer')
                    .map((m) => (
                      <option key={m.user_id} value={m.user_id}>
                        {m.name}
                      </option>
                    ))}
                </Select>
              </Field>
              <ErrorText error={update.error} />
            </>
          ) : (
            <dl className="space-y-3 text-sm">
              <div>
                <dt className="text-muted">Status</dt>
                <dd><StatusBadge status={t.status} /></dd>
              </div>
              <div>
                <dt className="text-muted">Priority</dt>
                <dd><PriorityLabel priority={t.priority} /></dd>
              </div>
              <div>
                <dt className="text-muted">Assignee</dt>
                <dd>{nameOf(t.assignee_id)}</dd>
              </div>
            </dl>
          )}
        </section>
        {can('ticket:delete') && (
          <Button
            variant="danger"
            className="w-full"
            onClick={() => {
              if (window.confirm(`Delete ticket #${t.number}? This cannot be undone.`)) remove.mutate()
            }}
          >
            Delete ticket
          </Button>
        )}
      </aside>
    </div>
  )
}
