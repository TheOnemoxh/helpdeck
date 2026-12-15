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

// One refresh at a time: concurrent 401s wait for the same promise instead of each rotating
// the refresh token (which the server would treat as token reuse and revoke the session).
let refreshing: Promise<boolean> | null = null

async function refreshTokens(): Promise<boolean> {
  const refresh = tokens.refresh
  if (!refresh) return false
  refreshing ??= fetch(`${API_URL}/api/v1/auth/refresh`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ refresh_token: refresh }),
  })
    .then(async (res) => {
      if (!res.ok) {
        tokens.clear()
        return false
      }
      tokens.save((await res.json()) as TokenPair)
      return true
    })
    .finally(() => {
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
