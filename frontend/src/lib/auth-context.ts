import { createContext, use } from 'react'
import type { Me, TokenPair } from './types'

export interface AuthState {
  me: Me | undefined
  loading: boolean
  signIn: (pair: TokenPair) => Promise<void>
  signOut: () => Promise<void>
  can: (permission: string) => boolean
}

export const AuthContext = createContext<AuthState | null>(null)

export function useAuth(): AuthState {
  const ctx = use(AuthContext)
  if (!ctx) throw new Error('useAuth must be used inside AuthProvider')
  return ctx
}
