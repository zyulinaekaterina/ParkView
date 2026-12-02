import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from 'react'
import { AccountApiError, accountJson, accountRequest, isUnauthorized } from '../lib/accountApi'
import type { LoginRequest, RegisterRequest, User } from '../types'

type AuthContextValue = {
  user: User | null
  pending: boolean
  login: (body: LoginRequest) => Promise<string | null>
  register: (body: RegisterRequest) => Promise<string | null>
  logout: () => Promise<string | null>
  expireSession: (expected: User) => void
}

type SessionState = { status: 'loading' } | { status: 'error' } | { status: 'ready'; user: User | null }

const AuthContext = createContext<AuthContextValue | null>(null)

export function AuthProvider({ children }: { children: ReactNode }) {
  const [session, setSession] = useState<SessionState>({ status: 'loading' })
  const [attempt, setAttempt] = useState(0)
  const [pending, setPending] = useState(false)
  const inFlight = useRef(false)

  useEffect(() => {
    const stop = new AbortController()
    accountJson<User>('/auth/me', { signal: stop.signal })
      .then((user) => {
        if (!stop.signal.aborted) setSession({ status: 'ready', user })
      })
      .catch((error: unknown) => {
        if (stop.signal.aborted) return
        setSession(isUnauthorized(error) ? { status: 'ready', user: null } : { status: 'error' })
      })
    return () => stop.abort()
  }, [attempt])

  async function changeSession(action: () => Promise<User | null>): Promise<string | null> {
    if (inFlight.current) return null
    inFlight.current = true
    setPending(true)
    try {
      setSession({ status: 'ready', user: await action() })
      return null
    } catch (error) {
      return error instanceof AccountApiError ? error.message : 'Сервер аккаунтов недоступен. Повторите попытку.'
    } finally {
      inFlight.current = false
      setPending(false)
    }
  }

  const expireSession = useCallback((expected: User) => {
    setSession((current) =>
      current.status === 'ready' && current.user === expected ? { status: 'ready', user: null } : current,
    )
  }, [])

  function retry() {
    setSession({ status: 'loading' })
    setAttempt((current) => current + 1)
  }

  if (session.status === 'loading') {
    return <p className="empty-state" role="status">Проверяем сессию…</p>
  }
  if (session.status === 'error') {
    return (
      <div className="empty-state">
        <p role="status">Не удалось подключиться к серверу аккаунтов.</p>
        <button type="button" className="btn-primary empty-cta" onClick={retry}>Повторить</button>
      </div>
    )
  }

  const value: AuthContextValue = {
    user: session.user,
    pending,
    login: (body) => changeSession(() => accountJson<User>('/auth/login', { method: 'POST', body })),
    register: (body) => changeSession(() => accountJson<User>('/auth/register', { method: 'POST', body })),
    logout: () => changeSession(async () => {
      await accountRequest('/auth/session', { method: 'DELETE' })
      return null
    }),
    expireSession,
  }

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

export function useAuth() {
  const ctx = useContext(AuthContext)
  if (!ctx) throw new Error('useAuth must be used within AuthProvider')
  return ctx
}
