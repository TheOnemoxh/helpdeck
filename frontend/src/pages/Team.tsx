import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { Button, EmptyState, ErrorText, Field, Input, PageHeader, Panel, Select } from '../components/ui'
import { api, del, patch, post } from '../lib/api'
import { useAuth } from '../lib/auth-context'
import { formatDate } from '../lib/format'
import { useMembers } from '../lib/hooks'
import type { Invitation, Role } from '../lib/types'

const ROLE_HELP: Record<Role, string> = {
  owner: 'Everything, including billing',
  admin: 'Manages the team, settings and integrations',
  agent: 'Works tickets and writes internal notes',
  viewer: 'Reads tickets and public replies',
}
const RANK: Record<Role, number> = { viewer: 0, agent: 1, admin: 2, owner: 3 }

export function TeamPage() {
  const { me, can } = useAuth()
  const queryClient = useQueryClient()
  const members = useMembers()
  const manage = can('member:manage')
  const invitations = useQuery({
    queryKey: ['invitations'],
    queryFn: () => api<Invitation[]>('/invitations'),
    enabled: manage,
  })
  const [email, setEmail] = useState('')
  const [role, setRole] = useState<Role>('agent')
  const myRole = me?.tenant.role ?? 'viewer'
  const assignable = (['viewer', 'agent', 'admin', 'owner'] as Role[]).filter((r) => myRole === 'owner' || RANK[r] < RANK[myRole])

  const refresh = () => Promise.all([
    queryClient.invalidateQueries({ queryKey: ['members'] }),
    queryClient.invalidateQueries({ queryKey: ['invitations'] }),
  ])
  const invite = useMutation({
    mutationFn: () => post<Invitation>('/invitations', { email, role }),
    onSuccess: async () => {
      setEmail('')
      await refresh()
    },
  })
  const changeRole = useMutation({
    mutationFn: ({ userId, newRole }: { userId: string; newRole: Role }) => patch(`/members/${userId}`, { role: newRole }),
    onSuccess: refresh,
  })
  const remove = useMutation({ mutationFn: (userId: string) => del(`/members/${userId}`), onSuccess: refresh })
  const revoke = useMutation({ mutationFn: (id: string) => del(`/invitations/${id}`), onSuccess: refresh })

  return (
    <>
      <PageHeader title="Team" description="Everyone in this workspace and what they can do." />
      <div className="space-y-6">
        {manage && (
          <Panel title="Invite a teammate">
            <form
              className="grid gap-4 sm:grid-cols-[1fr_12rem_auto] sm:items-end"
              onSubmit={(e) => {
                e.preventDefault()
                invite.mutate()
              }}
            >
              <Field label="Email">
                <Input type="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
              </Field>
              <Field label="Role">
                <Select value={role} onChange={(e) => setRole(e.target.value as Role)}>
                  {assignable.map((r) => (
                    <option key={r} value={r}>
                      {r[0].toUpperCase() + r.slice(1)}
                    </option>
                  ))}
                </Select>
              </Field>
              <Button type="submit" disabled={invite.isPending}>
                Send invitation
              </Button>
            </form>
            <p className="mt-2 text-sm text-muted">{ROLE_HELP[role]}. The invitation link is valid for 7 days.</p>
            <div className="mt-3 space-y-3">
              <ErrorText error={invite.error} />
              {invite.data?.invite_url && (
                <div className="rounded-md border border-ok/30 bg-emerald-50 p-4 text-sm">
                  <p className="font-semibold">Invitation created for {invite.data.email}</p>
                  <p className="mt-1 text-muted">This demo does not send e-mail. Open the link in a private window to join as them.</p>
                  <code className="mt-2 block break-all rounded bg-surface px-2 py-1.5 font-mono text-xs">{invite.data.invite_url}</code>
                </div>
              )}
            </div>
          </Panel>
        )}

        <Panel title={`Members (${members.data?.length ?? 0})`}>
          <ErrorText error={changeRole.error ?? remove.error} />
          <ul className="-my-2 divide-y divide-line">
            {members.data?.map((m) => {
              const canEdit = manage && m.user_id !== me?.user.id && (myRole === 'owner' || RANK[m.role] < RANK[myRole])
              return (
                <li key={m.user_id} className="flex flex-wrap items-center justify-between gap-3 py-3">
                  <div>
                    <p className="font-medium">
                      {m.name} {m.user_id === me?.user.id && <span className="text-muted">(you)</span>}
                    </p>
                    <p className="text-sm text-muted">{m.email}</p>
                  </div>
                  <div className="flex items-center gap-2">
                    {canEdit ? (
                      <>
                        <Select
                          aria-label={`Role for ${m.name}`}
                          className="w-32"
                          value={m.role}
                          onChange={(e) => changeRole.mutate({ userId: m.user_id, newRole: e.target.value as Role })}
                        >
                          {assignable.map((r) => (
                            <option key={r} value={r}>
                              {r[0].toUpperCase() + r.slice(1)}
                            </option>
                          ))}
                        </Select>
                        <Button
                          variant="ghost"
                          onClick={() => window.confirm(`Remove ${m.name} from this workspace?`) && remove.mutate(m.user_id)}
                        >
                          Remove
                        </Button>
                      </>
                    ) : (
                      <span className="text-sm capitalize text-muted">{m.role}</span>
                    )}
                  </div>
                </li>
              )
            })}
          </ul>
        </Panel>

        {manage && (
          <Panel title="Pending invitations">
            {invitations.data?.length ? (
              <ul className="-my-2 divide-y divide-line">
                {invitations.data.map((i) => (
                  <li key={i.id} className="flex items-center justify-between gap-3 py-3">
                    <div>
                      <p className="font-medium">{i.email}</p>
                      <p className="text-sm text-muted">
                        {i.role[0].toUpperCase() + i.role.slice(1)}, expires {formatDate(i.expires_at)}
                      </p>
                    </div>
                    <Button variant="ghost" onClick={() => revoke.mutate(i.id)}>
                      Revoke
                    </Button>
                  </li>
                ))}
              </ul>
            ) : (
              <EmptyState title="No pending invitations" />
            )}
          </Panel>
        )}
      </div>
    </>
  )
}
