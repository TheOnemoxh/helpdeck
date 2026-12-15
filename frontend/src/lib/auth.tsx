import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useCallback, useState, type ReactNode } from 'react'
import { api, post, tokens } from './api'
import { AuthContext } from './auth-context'
import type { Me, TokenPair } from './types'

const fetchMe = () => api<Me>('/auth/me')

export function AuthProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient()
  // Part of the query key, so signing in or switching workspace starts a fresh "me" query.
  const [session, setSession] = useState<string | null>(() => tokens.access)
  const { data: me, isLoading } = useQuery({
    queryKey: ['me', session],
    queryFn: fetchMe,
    enabled: Boolean(session),
    retry: false,
    staleTime: 60_000,
  })

  const signIn = useCallback(
    async (pair: TokenPair) => {
      tokens.save(pair)
      queryClient.removeQueries()
      await queryClient.fetchQuery({ queryKey: ['me', pair.access_token], queryFn: fetchMe })
      setSession(pair.access_token)
    },
    [queryClient],
  )

  const signOut = useCallback(async () => {
    const refresh = tokens.refresh
    tokens.clear()
    setSession(null)
    queryClient.removeQueries()
    if (refresh) await post('/auth/logout', { refresh_token: refresh }).catch(() => undefined)
  }, [queryClient])

  const can = useCallback((permission: string) => Boolean(me?.permissions.includes(permission)), [me])

  return (
    <AuthContext value={{ me, loading: isLoading && Boolean(session), signIn, signOut, can }}>
      {children}
    </AuthContext>
  )
}
