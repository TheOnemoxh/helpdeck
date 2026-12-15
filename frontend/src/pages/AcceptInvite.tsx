import { useMutation, useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router'
import { Button, ErrorText, Field, Input, Spinner } from '../components/ui'
import { api, post } from '../lib/api'
import { useAuth } from '../lib/auth-context'
import type { Role, TokenPair } from '../lib/types'
import { AuthShell } from './Auth'

interface Preview {
  tenant_name: string
  email: string
  role: Role
  account_exists: boolean
}

export function AcceptInvitePage() {
  const [params] = useSearchParams()
  const token = params.get('token') ?? ''
  const { signIn } = useAuth()
  const navigate = useNavigate()
  const [name, setName] = useState('')
  const [password, setPassword] = useState('')
  const preview = useQuery({
    queryKey: ['invite', token],
    queryFn: () => api<Preview>(`/invitations/preview?token=${encodeURIComponent(token)}`),
    retry: false,
  })
  const accept = useMutation({
    mutationFn: () => post<TokenPair>('/invitations/accept', { token, password, name: name || undefined }),
    onSuccess: async (pair) => {
      await signIn(pair)
      navigate('/')
    },
  })

  if (preview.isLoading) return <Spinner />
  if (preview.error || !preview.data) {
    return (
      <AuthShell title="Invitation not valid">
        <ErrorText error={preview.error} />
        <p className="mt-4 text-sm text-muted">Ask the person who invited you to send a new invitation.</p>
      </AuthShell>
    )
  }
  const invite = preview.data
  return (
    <AuthShell title={`Join ${invite.tenant_name}`}>
      <p className="mb-6 text-muted">
        You were invited as <strong className="text-ink">{invite.role}</strong> with {invite.email}.
      </p>
      <form
        className="space-y-4"
        onSubmit={(e) => {
          e.preventDefault()
          accept.mutate()
        }}
      >
        {!invite.account_exists && (
          <Field label="Your name">
            <Input required value={name} onChange={(e) => setName(e.target.value)} />
          </Field>
        )}
        <Field
          label={invite.account_exists ? 'Your current password' : 'Choose a password'}
          hint={invite.account_exists ? 'You already have an account; confirm it is you.' : 'At least 10 characters.'}
        >
          <Input type="password" required minLength={10} value={password} onChange={(e) => setPassword(e.target.value)} />
        </Field>
        <ErrorText error={accept.error} />
        <Button type="submit" className="w-full" disabled={accept.isPending}>
          Join {invite.tenant_name}
        </Button>
      </form>
    </AuthShell>
  )
}
