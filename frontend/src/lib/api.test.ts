import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError, api, tokens } from './api'

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })

describe('api client', () => {
  beforeEach(() => {
    localStorage.clear()
    tokens.save({ access_token: 'old-access', refresh_token: 'refresh-1', token_type: 'bearer', expires_in: 900 })
  })
  afterEach(() => vi.restoreAllMocks())

  it('refreshes once and retries when the access token expired', async () => {
    const fetchMock = vi
      .spyOn(globalThis, 'fetch')
      .mockResolvedValueOnce(json(401, { detail: 'expired' }))
      .mockResolvedValueOnce(json(401, { detail: 'expired' }))
      .mockResolvedValueOnce(
        json(200, { access_token: 'new-access', refresh_token: 'refresh-2', token_type: 'bearer', expires_in: 900 }),
      )
      .mockImplementation(async () => json(200, { ok: true }))

    const [a, b] = await Promise.all([api('/tickets'), api('/members')])
    expect(a).toEqual({ ok: true })
    expect(b).toEqual({ ok: true })
    const refreshCalls = fetchMock.mock.calls.filter(([url]) => String(url).endsWith('/auth/refresh'))
    // Two parallel 401s share a single refresh, so the server never sees token reuse.
    expect(refreshCalls).toHaveLength(1)
    expect(tokens.access).toBe('new-access')
  })

  it('uses the tokens another tab already rotated instead of reusing the old refresh token', async () => {
    // Another tab holds the lock first and saves a new pair before this tab gets it.
    const locks = {
      request: async (_name: string, callback: () => Promise<boolean>) => {
        tokens.save({ access_token: 'from-other-tab', refresh_token: 'refresh-2', token_type: 'bearer', expires_in: 900 })
        return callback()
      },
    }
    vi.stubGlobal('navigator', { ...navigator, locks })
    const fetchMock = vi
      .spyOn(globalThis, 'fetch')
      .mockResolvedValueOnce(json(401, { detail: 'expired' }))
      .mockImplementation(async () => json(200, { ok: true }))
    await expect(api('/tickets')).resolves.toEqual({ ok: true })
    expect(fetchMock.mock.calls.some(([url]) => String(url).endsWith('/auth/refresh'))).toBe(false)
    const retried = new Headers(fetchMock.mock.calls[1][1]?.headers)
    expect(retried.get('Authorization')).toBe('Bearer from-other-tab')
    vi.unstubAllGlobals()
  })

  it('turns API errors into ApiError with the server message and code', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(json(402, { detail: 'Upgrade to add more.', code: 'plan_limit_reached' }))
    const error = await api('/tickets').catch((e: unknown) => e)
    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({ status: 402, message: 'Upgrade to add more.', code: 'plan_limit_reached' })
  })

  it('formats validation errors with the field name', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      json(422, { detail: [{ loc: ['body', 'email'], msg: 'value is not a valid email address' }] }),
    )
    await expect(api('/auth/register')).rejects.toThrow('email: value is not a valid email address')
  })
})
