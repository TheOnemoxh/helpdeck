import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { useNavigate } from 'react-router'
import { Button, EmptyState, ErrorText, Field, Input, PageHeader, Panel, Select } from '../components/ui'
import { api, del, patch, post, put } from '../lib/api'
import { useAuth } from '../lib/auth-context'
import { formatDate, timeAgo } from '../lib/format'
import type { ApiKey, Delivery, Role, SlaPolicy, Webhook, WorkspaceInfo } from '../lib/types'

function SlaSettings() {
  const policies = useQuery({ queryKey: ['sla'], queryFn: () => api<SlaPolicy[]>('/tenant/sla-policies') })
  return (
    <Panel title="First reply targets">
      <p className="mb-4 text-sm text-muted">
        How long the team has to send the first public reply, by priority. Tickets past their target are flagged and the
        assignee is emailed.
      </p>
      {policies.data && <SlaForm policies={policies.data} />}
    </Panel>
  )
}

function SlaForm({ policies }: { policies: SlaPolicy[] }) {
  const queryClient = useQueryClient()
  const [draft, setDraft] = useState<Record<string, number>>(() =>
    Object.fromEntries(policies.map((p) => [p.priority, p.first_response_minutes])),
  )
  const save = useMutation({
    mutationFn: () =>
      put<SlaPolicy[]>('/tenant/sla-policies', Object.entries(draft).map(([priority, minutes]) => ({ priority, first_response_minutes: minutes }))),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['sla'] }),
  })
  return (
    <form
      className="space-y-4"
      onSubmit={(e) => {
        e.preventDefault()
        save.mutate()
      }}
    >
      <div className="grid gap-4 sm:grid-cols-4">
        {policies.map((p) => (
          <Field key={p.priority} label={`${p.priority[0].toUpperCase()}${p.priority.slice(1)} (minutes)`}>
            <Input
              type="number"
              min={5}
              value={draft[p.priority] ?? ''}
              onChange={(e) => setDraft({ ...draft, [p.priority]: Number(e.target.value) })}
            />
          </Field>
        ))}
      </div>
      <ErrorText error={save.error} />
      <Button type="submit" disabled={save.isPending}>
        {save.isSuccess ? 'Saved' : 'Save targets'}
      </Button>
    </form>
  )
}

function SecretOnce({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-md border border-ok/30 bg-emerald-50 p-4 text-sm">
      <p className="font-semibold">{label}</p>
      <p className="mt-1 text-muted">Copy it now. It will not be shown again.</p>
      <code className="mt-2 block break-all rounded bg-surface px-2 py-1.5 font-mono text-xs">{value}</code>
    </div>
  )
}

function ApiKeys() {
  const queryClient = useQueryClient()
  const keys = useQuery({ queryKey: ['api-keys'], queryFn: () => api<ApiKey[]>('/api-keys') })
  const [name, setName] = useState('')
  const [role, setRole] = useState<Role>('agent')
  const create = useMutation({
    mutationFn: () => post<ApiKey>('/api-keys', { name, role }),
    onSuccess: async () => {
      setName('')
      await queryClient.invalidateQueries({ queryKey: ['api-keys'] })
    },
  })
  const revoke = useMutation({
    mutationFn: (id: string) => del(`/api-keys/${id}`),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['api-keys'] }),
  })
  return (
    <Panel title="API keys">
      <p className="mb-4 text-sm text-muted">
        Let other systems create and read tickets. Send the key in the <code>X-API-Key</code> header.
      </p>
      <form
        className="grid gap-4 sm:grid-cols-[1fr_11rem_auto] sm:items-end"
        onSubmit={(e) => {
          e.preventDefault()
          create.mutate()
        }}
      >
        <Field label="Name">
          <Input required placeholder="Website contact form" value={name} onChange={(e) => setName(e.target.value)} />
        </Field>
        <Field label="Access">
          <Select value={role} onChange={(e) => setRole(e.target.value as Role)}>
            <option value="viewer">Read only</option>
            <option value="agent">Read and write</option>
          </Select>
        </Field>
        <Button type="submit" disabled={create.isPending}>
          Create key
        </Button>
      </form>
      <div className="mt-4 space-y-4">
        <ErrorText error={create.error} />
        {create.data?.key && <SecretOnce label={`Key for ${create.data.name}`} value={create.data.key} />}
        {keys.data?.length ? (
          <ul className="divide-y divide-line">
            {keys.data.map((k) => (
              <li key={k.id} className="flex items-center justify-between gap-3 py-3">
                <div>
                  <p className="font-medium">
                    {k.name} <code className="ml-1 text-xs text-muted">{k.prefix}…</code>
                  </p>
                  <p className="text-sm text-muted">
                    {k.revoked_at
                      ? `Revoked ${timeAgo(k.revoked_at)}`
                      : k.last_used_at
                        ? `Last used ${timeAgo(k.last_used_at)}`
                        : 'Never used'}
                  </p>
                </div>
                {!k.revoked_at && (
                  <Button variant="ghost" onClick={() => revoke.mutate(k.id)}>
                    Revoke
                  </Button>
                )}
              </li>
            ))}
          </ul>
        ) : (
          <EmptyState title="No API keys" />
        )}
      </div>
    </Panel>
  )
}

function Deliveries({ webhookId }: { webhookId: string }) {
  const queryClient = useQueryClient()
  const redeliver = useMutation({
    mutationFn: (deliveryId: string) => post(`/webhooks/${webhookId}/deliveries/${deliveryId}/redeliver`),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['deliveries', webhookId] }),
  })
  const deliveries = useQuery({
    queryKey: ['deliveries', webhookId],
    queryFn: () => api<Delivery[]>(`/webhooks/${webhookId}/deliveries?limit=10`),
    refetchInterval: 5000,
  })
  if (!deliveries.data?.length) return <p className="text-sm text-muted">No deliveries yet.</p>
  return (
    <table className="w-full text-left text-sm">
      <tbody className="divide-y divide-line">
        {deliveries.data.map((d) => (
          <tr key={d.id}>
            <td className="py-1.5 pr-3">{d.event}</td>
            <td
              className={`py-1.5 pr-3 font-medium ${d.status === 'succeeded' ? 'text-ok' : d.status === 'failed' ? 'text-breach' : 'text-risk'}`}
            >
              {d.status === 'pending' && d.attempts > 0 ? `Retrying (${d.attempts} attempts)` : d.status}
            </td>
            <td className="py-1.5 pr-3 text-muted">{d.last_error ?? (d.response_status ? `HTTP ${d.response_status}` : '')}</td>
            <td className="py-1.5 pr-3 text-right text-muted">{formatDate(d.created_at)}</td>
            <td className="py-1.5 text-right">
              {d.status !== 'pending' && (
                <button className="text-xs font-semibold text-signal hover:underline" onClick={() => redeliver.mutate(d.id)}>
                  Send again
                </button>
              )}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}

function Webhooks() {
  const queryClient = useQueryClient()
  const hooks = useQuery({ queryKey: ['webhooks'], queryFn: () => api<Webhook[]>('/webhooks') })
  const types = useQuery({ queryKey: ['webhook-types'], queryFn: () => api<string[]>('/webhooks/event-types') })
  const [url, setUrl] = useState('')
  const [events, setEvents] = useState<string[]>(['ticket.created'])
  const invalidate = () => queryClient.invalidateQueries({ queryKey: ['webhooks'] })
  const create = useMutation({
    mutationFn: () => post<Webhook>('/webhooks', { url, events }),
    onSuccess: async () => {
      setUrl('')
      await invalidate()
    },
  })
  const remove = useMutation({ mutationFn: (id: string) => del(`/webhooks/${id}`), onSuccess: invalidate })
  const test = useMutation({
    mutationFn: (id: string) => post(`/webhooks/${id}/test`),
    onSuccess: (_, id) => queryClient.invalidateQueries({ queryKey: ['deliveries', id] }),
  })
  const toggle = useMutation({
    mutationFn: (hook: Webhook) => patch<Webhook>(`/webhooks/${hook.id}`, { active: !hook.active }),
    onSuccess: invalidate,
  })
  const rotate = useMutation({ mutationFn: (id: string) => post<{ secret: string }>(`/webhooks/${id}/rotate-secret`) })
  return (
    <Panel title="Webhooks">
      <p className="mb-4 text-sm text-muted">
        Helpdeck POSTs a signed JSON event to your URL. Verify the <code>Helpdeck-Signature</code> header with the
        endpoint secret. Failed deliveries are tried up to 6 times, with longer waits between attempts.
      </p>
      <form
        className="space-y-4"
        onSubmit={(e) => {
          e.preventDefault()
          create.mutate()
        }}
      >
        <Field label="Endpoint URL">
          <Input type="url" required placeholder="https://example.com/hooks/helpdeck" value={url} onChange={(e) => setUrl(e.target.value)} />
        </Field>
        <fieldset className="flex flex-wrap gap-x-5 gap-y-2">
          <legend className="mb-2 text-sm font-medium">Events</legend>
          {types.data?.map((t) => (
            <label key={t} className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={events.includes(t)}
                onChange={(e) => setEvents(e.target.checked ? [...events, t] : events.filter((x) => x !== t))}
              />
              {t}
            </label>
          ))}
        </fieldset>
        <ErrorText error={create.error} />
        <Button type="submit" disabled={create.isPending || events.length === 0}>
          Add endpoint
        </Button>
      </form>
      <div className="mt-6 space-y-4">
        {create.data?.secret && <SecretOnce label="Signing secret" value={create.data.secret} />}
        {rotate.data?.secret && <SecretOnce label="New signing secret (the old one no longer works)" value={rotate.data.secret} />}
        <ErrorText error={toggle.error ?? rotate.error ?? test.error ?? remove.error} />
        {hooks.data?.map((h) => (
          <div key={h.id} className="rounded-md border border-line p-4">
            <div className="mb-3 flex flex-wrap items-start justify-between gap-3">
              <div className="min-w-0">
                <p className="truncate font-medium">{h.url}</p>
                <p className="text-sm text-muted">
                  {h.active ? h.events.join(', ') : 'Paused: no events are sent'}
                </p>
              </div>
              <div className="flex flex-wrap gap-2">
                <Button variant="secondary" onClick={() => test.mutate(h.id)} disabled={!h.active}>
                  Send test event
                </Button>
                <Button variant="ghost" onClick={() => toggle.mutate(h)}>
                  {h.active ? 'Pause' : 'Resume'}
                </Button>
                <Button variant="ghost" onClick={() => rotate.mutate(h.id)}>
                  New secret
                </Button>
                <Button variant="ghost" onClick={() => remove.mutate(h.id)}>
                  Delete
                </Button>
              </div>
            </div>
            <Deliveries webhookId={h.id} />
          </div>
        ))}
      </div>
    </Panel>
  )
}

function InboundEmail() {
  const workspace = useQuery({ queryKey: ['tenant'], queryFn: () => api<WorkspaceInfo>('/tenant') })
  if (!workspace.data?.inbound_address) return null
  return (
    <Panel title="Support e-mail">
      <p className="mb-3 text-sm text-muted">
        Mail sent to this address opens a ticket. Forward your public support address to it. Customers answer replies by
        e-mail, and their answers land on the ticket.
      </p>
      <code className="block break-all rounded bg-canvas px-2 py-1.5 font-mono text-xs">{workspace.data.inbound_address}</code>
    </Panel>
  )
}

function DeleteWorkspace() {
  const { me, signOut } = useAuth()
  const navigate = useNavigate()
  const [confirm, setConfirm] = useState('')
  const remove = useMutation({
    mutationFn: () => api<void>('/tenant', { method: 'DELETE', body: JSON.stringify({ confirm_name: confirm }) }),
    onSuccess: async () => {
      await signOut()
      navigate('/login')
    },
  })
  if (!me) return null
  return (
    <Panel title="Delete workspace">
      <form
        className="space-y-3"
        onSubmit={(e) => {
          e.preventDefault()
          remove.mutate()
        }}
      >
        <p className="text-sm text-muted">
          Deletes {me.tenant.name} with all its tickets, members, keys and webhooks. This cannot be undone.
        </p>
        <Field label={`Type ${me.tenant.name} to confirm`}>
          <Input required value={confirm} onChange={(e) => setConfirm(e.target.value)} />
        </Field>
        <ErrorText error={remove.error} />
        <Button type="submit" variant="danger" disabled={remove.isPending || confirm !== me.tenant.name}>
          Delete workspace
        </Button>
      </form>
    </Panel>
  )
}

export function SettingsPage() {
  const { can } = useAuth()
  return (
    <>
      <PageHeader title="Settings" />
      <div className="space-y-6">
        <SlaSettings />
        <InboundEmail />
        {can('api_key:manage') && <ApiKeys />}
        {can('webhook:manage') && <Webhooks />}
        {can('tenant:delete') && <DeleteWorkspace />}
      </div>
    </>
  )
}
