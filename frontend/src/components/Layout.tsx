import { useMutation } from '@tanstack/react-query'
import clsx from 'clsx'
import { Link, NavLink, Navigate, Outlet, useNavigate } from 'react-router'
import { post } from '../lib/api'
import { useAuth } from '../lib/auth-context'
import type { TokenPair } from '../lib/types'
import { ErrorText, Spinner } from './ui'

const links = [
  { to: '/', label: 'Overview', end: true },
  { to: '/tickets', label: 'Tickets' },
  { to: '/team', label: 'Team', permission: 'member:read' },
  { to: '/settings', label: 'Settings', permission: 'settings:manage' },
  { to: '/billing', label: 'Plan and billing' },
  { to: '/audit', label: 'Activity log', permission: 'audit:read' },
  { to: '/account', label: 'Your account' },
]

function WorkspaceSwitcher() {
  const { me, signIn } = useAuth()
  const navigate = useNavigate()
  const switchTo = useMutation({
    mutationFn: (tenantId: string) => post<TokenPair>('/auth/switch-tenant', { tenant_id: tenantId }),
    onSuccess: async (pair) => {
      await signIn(pair)
      navigate('/')
    },
  })
  if (!me) return null
  if (me.tenants.length < 2) {
    return <p className="truncate text-base font-bold text-white">{me.tenant.name}</p>
  }
  return (
    <>
      <select
        aria-label="Workspace"
        className="w-full rounded-md border border-white/15 bg-white/5 px-2 py-1.5 text-sm font-semibold text-white"
        value={me.tenant.id}
        disabled={switchTo.isPending}
        onChange={(e) => switchTo.mutate(e.target.value)}
      >
        {me.tenants.map((t) => (
          <option key={t.id} value={t.id} className="text-ink">
            {t.name}
          </option>
        ))}
      </select>
      <ErrorText error={switchTo.error} />
    </>
  )
}

function Notices() {
  const { me } = useAuth()
  const resend = useMutation({ mutationFn: () => post('/auth/verify-email/resend') })
  if (!me) return null
  if (me.user.is_demo) {
    return (
      <p className="mb-6 rounded-md border border-signal/25 bg-signal-soft px-4 py-3 text-sm text-ink">
        This is your private copy of the demo workspace. Change anything you like: nobody else sees it, and it is deleted
        two hours after you started.
      </p>
    )
  }
  if (me.user.email_verified) return null
  return (
    <div className="mb-6 flex flex-wrap items-center justify-between gap-3 rounded-md border border-risk/30 bg-amber-50 px-4 py-3 text-sm">
      <p>
        {resend.isSuccess
          ? `We sent a new link to ${me.user.email}.`
          : `Confirm ${me.user.email} with the link we e-mailed you.`}
      </p>
      {!resend.isSuccess && (
        <button className="font-semibold text-signal hover:underline" disabled={resend.isPending} onClick={() => resend.mutate()}>
          Send the link again
        </button>
      )}
      <ErrorText error={resend.error} />
    </div>
  )
}

export function Layout() {
  const { me, loading, can, signOut } = useAuth()
  const navigate = useNavigate()
  if (loading) return <Spinner />
  if (!me) return <Navigate to="/login" replace />

  return (
    <div className="flex min-h-screen flex-col md:flex-row">
      <aside className="flex shrink-0 flex-col bg-ink px-4 py-5 text-white/80 md:sticky md:top-0 md:h-screen md:w-60">
        <div className="mb-6 space-y-2">
          <p className="text-sm font-semibold text-white/60">Helpdeck</p>
          <WorkspaceSwitcher />
          <p className="text-xs text-white/50 first-letter:uppercase">
            {me.tenant.role} on the {me.tenant.plan} plan
          </p>
        </div>
        <nav aria-label="Main" className="flex gap-1 overflow-x-auto md:flex-col">
          {links
            .filter((l) => !l.permission || can(l.permission))
            .map((l) => (
              <NavLink
                key={l.to}
                to={l.to}
                end={l.end}
                className={({ isActive }) =>
                  clsx(
                    'whitespace-nowrap rounded-md px-3 py-2 text-sm font-medium',
                    isActive ? 'bg-white/12 text-white' : 'hover:bg-white/6 hover:text-white',
                  )
                }
              >
                {l.label}
              </NavLink>
            ))}
        </nav>
        <div className="mt-auto hidden border-t border-white/10 pt-4 md:block">
          <Link to="/account" className="block truncate text-sm font-medium text-white hover:underline">
            {me.user.name}
          </Link>
          <p className="truncate text-xs text-white/50">{me.user.email}</p>
          <button
            className="mt-3 text-xs font-semibold text-white/70 hover:text-white"
            onClick={async () => {
              await signOut()
              navigate('/login')
            }}
          >
            Sign out
          </button>
        </div>
      </aside>
      <main className="min-w-0 flex-1 px-5 py-8 md:px-10">
        <div className="mx-auto max-w-6xl">
          <Notices />
          <Outlet />
        </div>
      </main>
    </div>
  )
}
