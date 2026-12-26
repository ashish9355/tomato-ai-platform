import { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react'
import type { ReactNode } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { TOKEN_KEY, UNAUTHORIZED_EVENT, api, clearToken, getToken, setToken } from './api'
import { toast } from './lib/stores'

interface AuthState {
  token: string | null
  /** null while the control plane is being asked. */
  loginRequired: boolean | null
  login: (token: string) => void
  logout: () => void
}

const AuthContext = createContext<AuthState | null>(null)

export function AuthProvider({ children }: { children: ReactNode }) {
  const [token, setTokenState] = useState<string | null>(() => getToken())
  const [loginRequired, setLoginRequired] = useState<boolean | null>(null)
  const qc = useQueryClient()

  useEffect(() => {
    let active = true
    api
      .authMode()
      .then((m) => active && setLoginRequired(m.login_required))
      .catch(() => active && setLoginRequired(true))
    return () => {
      active = false
    }
  }, [])

  const login = useCallback((t: string) => {
    setToken(t)
    setTokenState(t)
  }, [])

  const logout = useCallback(() => {
    clearToken()
    setTokenState(null)
    qc.clear()
  }, [qc])

  useEffect(() => {
    const onUnauthorized = () => {
      if (!getToken()) return
      toast.error('Your admin token was rejected (401). Please sign in again.', 'Session expired')
      logout()
    }
    const onStorage = (e: StorageEvent) => {
      if (e.key === null || e.key === TOKEN_KEY) setTokenState(getToken())
    }
    window.addEventListener(UNAUTHORIZED_EVENT, onUnauthorized)
    window.addEventListener('storage', onStorage)
    return () => {
      window.removeEventListener(UNAUTHORIZED_EVENT, onUnauthorized)
      window.removeEventListener('storage', onStorage)
    }
  }, [logout])

  const value = useMemo(() => ({ token, loginRequired, login, logout }), [token, loginRequired, login, logout])
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

export function useAuth(): AuthState {
  const ctx = useContext(AuthContext)
  if (!ctx) throw new Error('useAuth must be used inside <AuthProvider>')
  return ctx
}
