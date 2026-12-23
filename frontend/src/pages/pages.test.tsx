import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen } from '@testing-library/react'
import type { ReactNode } from 'react'
import { createMemoryRouter, RouterProvider } from 'react-router'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { AuthContext } from '../lib/auth-context'
import { ForgotPasswordPage } from './AccountLinks'
import { NotFoundPage, RouteErrorPage } from './NotFound'

function renderAt(path: string, routes: { path: string; element: ReactNode }[]) {
  const router = createMemoryRouter(
    [{ errorElement: <RouteErrorPage />, children: [...routes, { path: '*', element: <NotFoundPage /> }] }],
    { initialEntries: [path] },
  )
  const auth = { me: undefined, loading: false, signIn: vi.fn(), signOut: vi.fn(), can: () => false }
  render(
    <QueryClientProvider client={new QueryClient()}>
      <AuthContext value={auth}>
        <RouterProvider router={router} />
      </AuthContext>
    </QueryClientProvider>,
  )
}

function Boom(): ReactNode {
  throw new Error('render failure')
}

describe('pages', () => {
  afterEach(() => vi.restoreAllMocks())

  it('shows a not-found page for unknown addresses', () => {
    renderAt('/no/such/page', [])
    expect(screen.getByRole('heading', { name: 'Page not found' })).toBeInTheDocument()
  })

  it('shows an error page instead of a blank screen when a page crashes', () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined)
    renderAt('/boom', [{ path: '/boom', element: <Boom /> }])
    expect(screen.getByRole('heading', { name: 'Something went wrong' })).toBeInTheDocument()
  })

  it('answers the same way whether or not the e-mail has an account', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify({ detail: 'If that address has an account, a reset link is on its way.' }), {
        status: 202,
        headers: { 'Content-Type': 'application/json' },
      }),
    )
    renderAt('/forgot-password', [{ path: '/forgot-password', element: <ForgotPasswordPage /> }])
    fireEvent.change(screen.getByLabelText('Email'), { target: { value: 'someone@acme.com' } })
    fireEvent.click(screen.getByRole('button', { name: 'Send reset link' }))
    expect(await screen.findByText(/a reset link is on its way/)).toBeInTheDocument()
    expect(String(fetchMock.mock.calls[0][0])).toMatch(/\/auth\/password\/forgot$/)
  })
})
