import { useState } from 'react'
import type { FormEvent } from 'react'
import { Navigate, useLocation, useNavigate } from 'react-router-dom'
import { KeyRound, LogIn } from 'lucide-react'
import { ApiError, api, errorMessage } from '../api'
import { useAuth } from '../auth'
import { Spinner } from '../components/ui'

export default function Login() {
  const { token, loginRequired, login } = useAuth()
  const navigate = useNavigate()
  const location = useLocation()
  const from = (location.state as { from?: string } | null)?.from ?? '/'
  const [value, setValue] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  if (loginRequired === null) return null
  if (token || !loginRequired) return <Navigate to={from} replace />

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    const t = value.trim()
    if (!t) {
      setError('Please enter the admin token.')
      return
    }
    setBusy(true)
    setError(null)
    try {
      await api.validateToken(t)
      login(t)
      navigate(from === '/login' ? '/' : from, { replace: true })
    } catch (err) {
      if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
        setError('Invalid admin token. Check ADMIN_TOKEN on the control plane and try again.')
      } else {
        setError(errorMessage(err))
      }
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="flex min-h-full items-center justify-center bg-slate-950 px-4 py-12">
      <div className="pointer-events-none fixed inset-0 bg-[radial-gradient(ellipse_at_top,rgba(226,55,68,0.25),transparent_60%)]" />
      <div className="relative w-full max-w-sm">
        <div className="mb-6 text-center">
          <div className="text-5xl" aria-hidden>
            🍅
          </div>
          <h1 className="mt-3 text-xl font-semibold text-white">Tomato AI Platform</h1>
          <p className="mt-1 text-sm text-slate-400">Admin console for the internal LLM gateway</p>
        </div>
        <form onSubmit={submit} className="rounded-xl bg-white p-6 shadow-2xl">
          <label className="label" htmlFor="token">
            Admin token
          </label>
          <div className="relative">
            <KeyRound className="pointer-events-none absolute left-2.5 top-2.5 h-4 w-4 text-slate-400" />
            <input
              id="token"
              type="password"
              autoFocus
              autoComplete="current-password"
              className="input pl-8"
              placeholder="X-Admin-Token"
              value={value}
              onChange={(e) => setValue(e.target.value)}
            />
          </div>
          {error && <div className="mt-3 rounded-md border border-red-200 bg-red-50 p-2.5 text-sm text-red-700">{error}</div>}
          <button type="submit" className="btn btn-primary mt-4 w-full py-2" disabled={busy}>
            {busy ? <Spinner /> : <LogIn className="h-4 w-4" />}
            Sign in
          </button>
          <p className="mt-4 text-center text-xs text-slate-500">
            The token is stored in this browser's localStorage and sent as <code>X-Admin-Token</code>.
          </p>
        </form>
      </div>
    </div>
  )
}
