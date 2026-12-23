import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { useNavigate } from 'react-router'
import { Button, ErrorText, Field, Input, PageHeader, Panel } from '../components/ui'
import { api, patch, post } from '../lib/api'
import { useAuth } from '../lib/auth-context'
import type { User } from '../lib/types'

function Profile({ user }: { user: User }) {
  const queryClient = useQueryClient()
  const [name, setName] = useState(user.name)
  const save = useMutation({
    mutationFn: () => patch<User>('/auth/me', { name }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['me'] }),
  })
  return (
    <Panel title="Profile">
      <form
        className="grid gap-4 sm:grid-cols-[1fr_auto] sm:items-end"
        onSubmit={(e) => {
          e.preventDefault()
          save.mutate()
        }}
      >
        <Field label="Name">
          <Input required value={name} onChange={(e) => setName(e.target.value)} />
        </Field>
        <Button type="submit" disabled={save.isPending}>
          {save.isSuccess ? 'Saved' : 'Save name'}
        </Button>
      </form>
      <div className="mt-3">
        <ErrorText error={save.error} />
      </div>
    </Panel>
  )
}

function Password({ user }: { user: User }) {
  const { signOut } = useAuth()
  const navigate = useNavigate()
  const [current, setCurrent] = useState('')
  const [next, setNext] = useState('')
  const change = useMutation({
    mutationFn: () => patch<User>('/auth/me', { current_password: current || undefined, new_password: next }),
    // Changing the password signs out every session, this one included.
    onSuccess: async () => {
      await signOut()
      navigate('/login')
    },
  })
  return (
    <Panel title={user.has_password ? 'Change password' : 'Set a password'}>
      <form
        className="space-y-4"
        onSubmit={(e) => {
          e.preventDefault()
          change.mutate()
        }}
      >
        {user.has_password && (
          <Field label="Current password">
            <Input type="password" autoComplete="current-password" required value={current} onChange={(e) => setCurrent(e.target.value)} />
          </Field>
        )}
        <Field label="New password" hint="At least 10 characters. You will sign in again afterwards.">
          <Input type="password" autoComplete="new-password" required minLength={10} value={next} onChange={(e) => setNext(e.target.value)} />
        </Field>
        <ErrorText error={change.error} />
        <Button type="submit" disabled={change.isPending}>
          Save password
        </Button>
      </form>
    </Panel>
  )
}

function DangerZone({ user }: { user: User }) {
  const { me, signOut } = useAuth()
  const navigate = useNavigate()
  const [password, setPassword] = useState('')
  const leave = useMutation({
    mutationFn: () => post('/members/me/leave'),
    onSuccess: async () => {
      await signOut()
      navigate('/login')
    },
  })
  const remove = useMutation({
    mutationFn: () => api<void>('/auth/me', { method: 'DELETE', body: JSON.stringify({ password: password || undefined }) }),
    onSuccess: async () => {
      await signOut()
      navigate('/login')
    },
  })
  return (
    <Panel title="Leave or delete">
      <div className="space-y-6">
        <div>
          <p className="text-sm text-muted">
            Leave {me?.tenant.name}. Your tickets there become unassigned. A workspace always keeps at least one owner.
          </p>
          <Button variant="danger" className="mt-3" disabled={leave.isPending} onClick={() => leave.mutate()}>
            Leave {me?.tenant.name}
          </Button>
          <div className="mt-2">
            <ErrorText error={leave.error} />
          </div>
        </div>
        <form
          className="space-y-3 border-t border-line pt-5"
          onSubmit={(e) => {
            e.preventDefault()
            remove.mutate()
          }}
        >
          <p className="text-sm text-muted">
            Delete your account and every workspace where you are the only member. This cannot be undone.
          </p>
          {user.has_password && (
            <Field label="Password">
              <Input type="password" autoComplete="current-password" required value={password} onChange={(e) => setPassword(e.target.value)} />
            </Field>
          )}
          <ErrorText error={remove.error} />
          <Button type="submit" variant="danger" disabled={remove.isPending}>
            Delete my account
          </Button>
        </form>
      </div>
    </Panel>
  )
}

export function AccountPage() {
  const { me } = useAuth()
  if (!me) return null
  return (
    <>
      <PageHeader title="Your account" description={me.user.email} />
      <div className="space-y-6">
        <Profile user={me.user} />
        {!me.user.is_demo && <Password user={me.user} />}
        <DangerZone user={me.user} />
      </div>
    </>
  )
}
