import { useMutation } from '@tanstack/react-query'
import { useEffect, useRef, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router'
import { Button, ErrorText, Field, Input, Spinner } from '../components/ui'
import { post } from '../lib/api'
import { useAuth } from '../lib/auth-context'
import type { TokenPair, User } from '../lib/types'
import { AuthShell } from './Auth'

export function ForgotPasswordPage() {
  const [email, setEmail] = useState('')
  const send = useMutation({ mutationFn: () => post<{ detail: string }>('/auth/password/forgot', { email }) })
  return (
    <AuthShell title="Reset your password">
      {send.isSuccess ? (
        <p className="text-muted">{send.data.detail} The link works for 30 minutes.</p>
      ) : (
        <form
          className="space-y-4"
          onSubmit={(e) => {
            e.preventDefault()
            send.mutate()
          }}
        >
          <Field label="Email">
            <Input type="email" autoComplete="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
          </Field>
          <ErrorText error={send.error} />
          <Button type="submit" className="w-full" disabled={send.isPending}>
            Send reset link
          </Button>
        </form>
      )}
      <p className="mt-6 text-center text-sm text-muted">
        <Link to="/login" className="font-semibold text-signal hover:underline">
          Back to sign in
        </Link>
      </p>
    </AuthShell>
  )
}

export function ResetPasswordPage() {
  const [params] = useSearchParams()
  const { signIn } = useAuth()
  const navigate = useNavigate()
  const [password, setPassword] = useState('')
  const reset = useMutation({
    mutationFn: () => post<TokenPair>('/auth/password/reset', { token: params.get('token') ?? '', password }),
    onSuccess: async (pair) => {
      await signIn(pair)
      navigate('/')
    },
  })
  return (
    <AuthShell title="Choose a new password">
      <form
        className="space-y-4"
        onSubmit={(e) => {
          e.preventDefault()
          reset.mutate()
        }}
      >
        <Field label="New password" hint="At least 10 characters. You will be signed out everywhere else.">
          <Input type="password" autoComplete="new-password" required minLength={10} value={password} onChange={(e) => setPassword(e.target.value)} />
        </Field>
        <ErrorText error={reset.error} />
        <Button type="submit" className="w-full" disabled={reset.isPending}>
          Save password and sign in
        </Button>
      </form>
    </AuthShell>
  )
}

export function VerifyEmailPage() {
  const [params] = useSearchParams()
  const [state, setState] = useState<{ user?: User; error?: unknown }>({})
  const started = useRef(false)
  useEffect(() => {
    // Single-use link: do not send it twice when React runs effects twice in development.
    if (started.current) return
    started.current = true
    post<User>('/auth/verify-email', { token: params.get('token') ?? '' })
      .then((user) => setState({ user }))
      .catch((error: unknown) => setState({ error }))
  }, [params])
  return (
    <AuthShell title="Confirm your e-mail">
      {state.user ? (
        <p className="text-muted">Thanks, {state.user.email} is confirmed.</p>
      ) : state.error ? (
        <ErrorText error={state.error} />
      ) : (
        <Spinner label="Confirming" />
      )}
      <p className="mt-6 text-sm">
        <Link to="/" className="font-semibold text-signal hover:underline">
          Go to Helpdeck
        </Link>
      </p>
    </AuthShell>
  )
}
