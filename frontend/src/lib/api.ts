import type { TokenPair } from './types'

export const API_URL = (import.meta.env.VITE_API_URL as string | undefined) ?? 'http://localhost:8000'

const ACCESS = 'helpdeck.access'
const REFRESH = 'helpdeck.refresh'

export class ApiError extends Error {
  readonly status: number
  readonly code: string | undefined

  constructor(status: number, message: string, code?: string) {
    super(message)
    this.status = status
    this.code = code
  }
}

export const tokens = {
  get access() {
    return localStorage.getItem(ACCESS)
  },
  get refresh() {
    return localStorage.getItem(REFRESH)
  },
  save(pair: TokenPair) {
    localStorage.setItem(ACCESS, pair.access_token)
    localStorage.setItem(REFRESH, pair.refresh_token)
  },
  clear() {
    localStorage.removeItem(ACCESS)
    localStorage.removeItem(REFRESH)
  },
}

// One refresh at a time. Within a tab, concurrent 401s share one promise; across tabs, the Web
// Locks API serialises them. Without that, two tabs would send the same refresh token and the
// server would treat the second use as token theft and revoke the whole session.
let refreshing: Promise<boolean> | null = null

async function rotate(): Promise<boolean> {
  const refresh = tokens.refresh
  if (!refresh) return false
  const res = await fetch(`${API_URL}/api/v1/auth/refresh`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ refresh_token: refresh }),
  })
  if (!res.ok) {
    // Another tab may have rotated it in the meantime: only sign out if it is still ours.
    if (tokens.refresh === refresh) tokens.clear()
    return Boolean(tokens.access)
  }
  tokens.save((await res.json()) as TokenPair)
  return true
}

async function refreshTokens(): Promise<boolean> {
  const before = tokens.refresh
  if (!before) return false
  refreshing ??= (async () => {
    const locks = typeof navigator !== 'undefined' ? navigator.locks : undefined
    if (!locks) return rotate()
    return locks.request('helpdeck-token-refresh', async () => {
      // Re-read inside the lock: if another tab already rotated, use its new tokens.
      if (tokens.refresh && tokens.refresh !== before) return true
      return rotate()
    })
  })().finally(() => {
    refreshing = null
  })
  return refreshing
}

function messageFrom(body: unknown, status: number): { message: string; code?: string } {
  if (body && typeof body === 'object' && 'detail' in body) {
    const detail = (body as { detail: unknown; code?: string }).detail
    if (typeof detail === 'string') return { message: detail, code: (body as { code?: string }).code }
    if (Array.isArray(detail) && detail[0]?.msg) {
      const field = detail[0].loc?.slice(-1)[0]
      return { message: field ? `${field}: ${detail[0].msg}` : detail[0].msg }
    }
  }
  return { message: `Request failed (${status})` }
}

export async function api<T>(path: string, init: RequestInit = {}, retry = true): Promise<T> {
  const headers = new Headers(init.headers)
  if (init.body && !headers.has('Content-Type')) headers.set('Content-Type', 'application/json')
  if (tokens.access) headers.set('Authorization', `Bearer ${tokens.access}`)
  const res = await fetch(`${API_URL}/api/v1${path}`, { ...init, headers })
  if (res.status === 401 && retry && tokens.refresh && !path.startsWith('/auth/')) {
    if (await refreshTokens()) return api<T>(path, init, false)
  }
  if (res.status === 204) return undefined as T
  const body: unknown = await res.json().catch(() => null)
  if (!res.ok) {
    const { message, code } = messageFrom(body, res.status)
    throw new ApiError(res.status, message, code)
  }
  return body as T
}

export const post = <T>(path: string, data?: unknown) =>
  api<T>(path, { method: 'POST', body: data === undefined ? undefined : JSON.stringify(data) })
export const patch = <T>(path: string, data: unknown) =>
  api<T>(path, { method: 'PATCH', body: JSON.stringify(data) })
export const put = <T>(path: string, data: unknown) =>
  api<T>(path, { method: 'PUT', body: JSON.stringify(data) })
export const del = (path: string) => api<void>(path, { method: 'DELETE' })
