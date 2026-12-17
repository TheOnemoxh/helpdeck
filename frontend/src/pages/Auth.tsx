import { useMutation } from '@tanstack/react-query'
import { useState, type FormEvent, type ReactNode } from 'react'
import { Link, Navigate, useNavigate } from 'react-router'
import { SlaBar } from '../components/SlaBar'
import { Button, ErrorText, Field, Input } from '../components/ui'
import { api, post } from '../lib/api'
import { useAuth } from '../lib/auth-context'
import type { Ticket, TokenPair } from '../lib/types'

const MINUTE = 60_000
const NOW = Date.UTC(2026, 0, 12, 15, 0)

function sample(number: number, subject: string, ageMin: number, windowMin: number, answeredMin?: number): Ticket {
  const created = NOW - ageMin * MINUTE
  return {
    id: String(number), number, subject, description: '', requester_email: '', status: 'open',
    priority: 'high', assignee_id: null, sla_breached: false, resolved_at: null,
    created_at: new Date(created).toISOString(), updated_at: new Date(created).toISOString(),
    sla_due_at: new Date(created + windowMin * MINUTE).toISOString(),
    first_response_at: answeredMin ? new Date(created + answeredMin * MINUTE).toISOString() : null,
  }
}

const DEMO = [
  sample(412, 'Checkout fails with card ending 4242', 50, 60),
  sample(411, 'Export to CSV skips the last row', 70, 240),
  sample(409, 'How do I add a second admin?', 300, 1440, 95),
  sample(405, 'Webhook retries stopped overnight', 130, 120),
]

function AuthShell({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="grid min-h-screen lg:grid-cols-[1fr_minmax(420px,520px)]">
      <section className="hidden flex-col justify-between bg-ink p-12 text-white lg:flex">
        <p className="font-semibold text-white/70">Helpdeck</p>
        <div className="max-w-md">
          <p className="text-3xl leading-tight font-bold">Every ticket shows how long your team has left to answer.</p>
          <ul className="mt-10 space-y-5" aria-label="Example queue">
            {DEMO.map((t) => (
              <li key={t.id} className="flex items-center justify-between gap-6 border-b border-white/10 pb-4">
                <span className="truncate text-sm text-white/85">
                  <span className="text-white/45">#{t.number}</span> {t.subject}
                </span>
                <span className="[&_p]:text-white/70">
                  <SlaBar ticket={t} now={NOW} />
                </span>
              </li>
            ))}
          </ul>
        </div>
        <p className="text-sm text-white/50">Separate workspaces, roles for every teammate, and response targets per priority.</p>
      </section>
      <section className="flex items-center justify-center bg-surface px-6 py-12">
        <div className="w-full max-w-sm">
          <h1 className="text-2xl font-bold tracking-tight">{title}</h1>
          <div className="mt-8">{children}</div>
        </div>
      </section>
    </div>
  )
}

const GITHUB_LOGIN = import.meta.env.VITE_GITHUB_LOGIN === 'true'
const DEMO_MODE = import.meta.env.VITE_DEMO_MODE === 'true'
// Public demo account seeded by backend/app/scripts/seed.py (reset daily).
const DEMO_EMAIL = 'demo@northwind-demo.com'
const DEMO_PASSWORD = 'helpdeck-demo-2026'

function GithubButton() {
  const [error, setError] = useState<unknown>(null)
  return (
    <>
      <Button
        type="button"
        variant="secondary"
        className="w-full"
        onClick={async () => {
          try {
            const { url } = await api<{ url: string }>('/auth/github/authorize')
            window.location.assign(url)
          } catch (e) {
            setError(e)
          }
        }}
      >
        Continue with GitHub
      </Button>
      <ErrorText error={error} />
    </>
  )
}

export function LoginPage() {
  const { me, signIn } = useAuth()
  const navigate = useNavigate()
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const login = useMutation({
    mutationFn: () => post<TokenPair>('/auth/login', { email, password }),
    onSuccess: async (pair) => {
      await signIn(pair)
      navigate('/')
    },
  })
  if (me) return <Navigate to="/" replace />
  const submit = (e: FormEvent) => {
    e.preventDefault()
    login.mutate()
  }
  return (
    <AuthShell title="Sign in to Helpdeck">
      <form onSubmit={submit} className="space-y-4">
        <Field label="Email">
          <Input type="email" autoComplete="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
        </Field>
        <Field label="Password">
          <Input type="password" autoComplete="current-password" required value={password} onChange={(e) => setPassword(e.target.value)} />
        </Field>
        <ErrorText error={login.error} />
        <Button type="submit" className="w-full" disabled={login.isPending}>
          {login.isPending ? 'Signing in…' : 'Sign in'}
        </Button>
      </form>
      {DEMO_MODE && (
        <div className="mt-4 rounded-md border border-line bg-canvas p-3 text-sm">
          <p className="text-muted">
            Try the demo workspace as its owner: <span className="font-mono">{DEMO_EMAIL}</span>
          </p>
          <Button
            type="button"
            variant="secondary"
            className="mt-2 w-full"
            onClick={() => {
              setEmail(DEMO_EMAIL)
              setPassword(DEMO_PASSWORD)
            }}
          >
            Fill in the demo account
          </Button>
        </div>
      )}
      <div className="my-6 border-t border-line" />
      <div className="space-y-3">
        {GITHUB_LOGIN && <GithubButton />}
        <p className="text-center text-sm text-muted">
          New to Helpdeck?{' '}
          <Link to="/register" className="font-semibold text-signal hover:underline">
            Create a workspace
          </Link>
        </p>
      </div>
    </AuthShell>
  )
}

export function RegisterPage() {
  const { me, signIn } = useAuth()
  const navigate = useNavigate()
  const [form, setForm] = useState({ company_name: '', name: '', email: '', password: '' })
  const register = useMutation({
    mutationFn: () => post<TokenPair>('/auth/register', form),
    onSuccess: async (pair) => {
      await signIn(pair)
      navigate('/')
    },
  })
  if (me) return <Navigate to="/" replace />
  const set = (key: keyof typeof form) => (e: { target: { value: string } }) => setForm({ ...form, [key]: e.target.value })
  return (
    <AuthShell title="Create your workspace">
      <form
        onSubmit={(e) => {
          e.preventDefault()
          register.mutate()
        }}
        className="space-y-4"
      >
        <Field label="Company name">
          <Input required minLength={2} value={form.company_name} onChange={set('company_name')} />
        </Field>
        <Field label="Your name">
          <Input required autoComplete="name" value={form.name} onChange={set('name')} />
        </Field>
        <Field label="Work email">
          <Input type="email" required autoComplete="email" value={form.email} onChange={set('email')} />
        </Field>
        <Field label="Password" hint="At least 10 characters.">
          <Input type="password" required minLength={10} autoComplete="new-password" value={form.password} onChange={set('password')} />
        </Field>
        <ErrorText error={register.error} />
        <Button type="submit" className="w-full" disabled={register.isPending}>
          {register.isPending ? 'Creating…' : 'Create workspace'}
        </Button>
      </form>
      <p className="mt-6 text-center text-sm text-muted">
        Already have an account?{' '}
        <Link to="/login" className="font-semibold text-signal hover:underline">
          Sign in
        </Link>
      </p>
    </AuthShell>
  )
}

export { AuthShell }
