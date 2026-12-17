import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import clsx from 'clsx'
import { useSearchParams } from 'react-router'
import { Button, ErrorText, PageHeader, Panel, Spinner } from '../components/ui'
import { api, post } from '../lib/api'
import { useAuth } from '../lib/auth-context'
import { formatDate } from '../lib/format'
import type { Billing, Plan } from '../lib/types'

const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'}`

function Usage({ label, used, limit }: { label: string; used: number; limit: number | null }) {
  const share = limit ? Math.min(used / limit, 1) : 0
  return (
    <div>
      <div className="flex justify-between text-sm">
        <span>{label}</span>
        <span className="text-muted">
          {used} of {limit ?? 'unlimited'}
        </span>
      </div>
      <div className="mt-1.5 h-1.5 rounded-full bg-canvas ring-1 ring-line ring-inset">
        <div className={clsx('h-full rounded-full', share >= 0.9 ? 'bg-breach' : 'bg-signal')} style={{ width: `${share * 100}%` }} />
      </div>
    </div>
  )
}

export function BillingPage() {
  const { can } = useAuth()
  const [params] = useSearchParams()
  const billing = useQuery({ queryKey: ['billing'], queryFn: () => api<Billing>('/billing') })
  const redirect = (url: string) => window.location.assign(url)
  const checkout = useMutation({
    mutationFn: (plan: Plan) => post<{ url: string }>('/billing/checkout', { plan }),
    onSuccess: ({ url }) => redirect(url),
  })
  const queryClient = useQueryClient()
  const demoSwitch = useMutation({
    mutationFn: (plan: Plan) => post<Billing>('/billing/demo-plan', { plan }),
    onSuccess: (data) => {
      queryClient.setQueryData(['billing'], data)
      return queryClient.invalidateQueries({ queryKey: ['me'] })
    },
  })
  const portal = useMutation({
    mutationFn: () => post<{ url: string }>('/billing/portal'),
    onSuccess: ({ url }) => redirect(url),
  })

  if (billing.isLoading || !billing.data) return <Spinner />
  const b = billing.data
  const current = b.plans.find((p) => p.plan === b.plan)!
  const owner = can('billing:manage')

  return (
    <>
      <PageHeader
        title="Plan and billing"
        description={`This workspace is on the ${b.plan} plan${b.current_period_end ? `, renewing ${formatDate(b.current_period_end)}` : ''}.`}
        actions={
          owner &&
          b.plan !== 'free' && (
            <Button variant="secondary" onClick={() => portal.mutate()}>
              Manage subscription
            </Button>
          )
        }
      />
      {params.get('checkout') === 'success' && (
        <p className="mb-6 rounded-md border border-ok/30 bg-emerald-50 px-4 py-3 text-sm">
          Payment received. Your plan updates as soon as Stripe confirms it, usually within a few seconds.
        </p>
      )}
      {!b.billing_enabled && (
        <p className="mb-6 rounded-md border border-line bg-surface px-4 py-3 text-sm text-muted">
          {b.demo_mode
            ? 'This is a public demo, so plans switch instantly without payment. With Stripe keys configured, the same buttons open Stripe Checkout.'
            : 'Payments are not configured on this server. Add Stripe test keys to enable upgrades.'}
        </p>
      )}
      <div className="space-y-6">
        <Panel title="Usage this month">
          <div className="grid gap-6 sm:grid-cols-2">
            <Usage label="Members" used={b.seats_used} limit={current.seats} />
            <Usage label="Tickets" used={b.tickets_this_month} limit={current.tickets_per_month} />
          </div>
        </Panel>
        <ErrorText error={checkout.error ?? portal.error ?? demoSwitch.error} />
        <div className="grid gap-4 md:grid-cols-3">
          {b.plans.map((p) => (
            <section
              key={p.plan}
              className={clsx('flex flex-col rounded-lg border bg-surface p-5', p.plan === b.plan ? 'border-signal ring-1 ring-signal' : 'border-line')}
            >
              <h2 className="text-lg font-bold capitalize">{p.plan}</h2>
              <p className="mt-1 text-2xl font-bold">
                ${p.price_usd}
                <span className="text-sm font-normal text-muted"> per month</span>
              </p>
              <ul className="mt-4 flex-1 space-y-1.5 text-sm text-muted">
                <li>{plural(p.seats, 'member')}</li>
                <li>{p.tickets_per_month ? `${p.tickets_per_month.toLocaleString()} tickets a month` : 'Unlimited tickets'}</li>
                <li>{plural(p.webhooks, 'webhook endpoint')}</li>
                <li>{plural(p.api_keys, 'API key')}</li>
              </ul>
              <div className="mt-5">
                {p.plan === b.plan ? (
                  <p className="text-sm font-semibold text-signal">Current plan</p>
                ) : owner && !b.billing_enabled && b.demo_mode ? (
                  <Button className="w-full" variant={p.plan === 'free' ? 'secondary' : 'primary'} disabled={demoSwitch.isPending} onClick={() => demoSwitch.mutate(p.plan)}>
                    Switch to {p.plan[0].toUpperCase() + p.plan.slice(1)}
                  </Button>
                ) : p.plan !== 'free' && owner ? (
                  <Button className="w-full" disabled={!b.billing_enabled || checkout.isPending} onClick={() => checkout.mutate(p.plan)}>
                    Switch to {p.plan[0].toUpperCase() + p.plan.slice(1)}
                  </Button>
                ) : null}
              </div>
            </section>
          ))}
        </div>
        {!owner && <p className="text-sm text-muted">Only workspace owners can change the plan.</p>}
      </div>
    </>
  )
}
