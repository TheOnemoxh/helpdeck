import { useQuery } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { api } from './api'
import type { Member } from './types'

export function useMembers() {
  return useQuery({ queryKey: ['members'], queryFn: () => api<Member[]>('/members'), staleTime: 60_000 })
}

export function useMemberNames(): (id: string | null) => string {
  const { data } = useMembers()
  return (id) => (id ? (data?.find((m) => m.user_id === id)?.name ?? 'Former member') : 'Unassigned')
}

/** Re-renders every `ms` so countdowns stay current. */
export function useNow(ms = 30_000): number {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), ms)
    return () => clearInterval(id)
  }, [ms])
  return now
}
