import { useEffect, useRef, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router'
import { ErrorText, Spinner } from '../components/ui'
import { post } from '../lib/api'
import { useAuth } from '../lib/auth-context'
import type { TokenPair } from '../lib/types'
import { GITHUB_BROWSER_KEY } from './Auth'

export function GithubCallbackPage() {
  const [params] = useSearchParams()
  const { signIn } = useAuth()
  const navigate = useNavigate()
  const [error, setError] = useState<unknown>(null)
  const started = useRef(false)

  useEffect(() => {
    // The OAuth code is single use, so guard against React running the effect twice.
    if (started.current) return
    started.current = true
    const browserKey = sessionStorage.getItem(GITHUB_BROWSER_KEY) ?? ''
    sessionStorage.removeItem(GITHUB_BROWSER_KEY)
    post<TokenPair>('/auth/github/callback', { code: params.get('code'), state: params.get('state'), browser_key: browserKey })
      .then(signIn)
      .then(() => navigate('/', { replace: true }))
      .catch(setError)
  }, [params, signIn, navigate])

  return (
    <div className="mx-auto max-w-sm py-24">
      {error ? (
        <div className="space-y-4">
          <ErrorText error={error} />
          <Link to="/login" className="text-sm font-semibold text-signal">
            Back to sign in
          </Link>
        </div>
      ) : (
        <Spinner label="Signing in with GitHub" />
      )}
    </div>
  )
}
