import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from 'react'
import { AccountApiError, accountJson, accountRequest, isConflict, isUnauthorized } from '../lib/accountApi'
import type { User } from '../types'
import { AuthContext, type AuthContextValue } from './AuthContext'

const SESSION_CHANGED = 'session-changed'
type SessionState = { status: 'loading' } | { status: 'error' } | { status: 'ready'; user: User | null }

export function AuthProvider({ children }: { children: ReactNode }) {
  const [session, setSession] = useState<SessionState>({ status: 'loading' })
  const [pending, setPending] = useState(false)
  const inFlight = useRef(false)
  const recheck = useRef(false)
  const sessionRequest = useRef<AbortController | null>(null)
  const channel = useRef<BroadcastChannel | null>(null)

  const readSession = useCallback(() => {
    if (inFlight.current) {
      recheck.current = true
      return
    }

    sessionRequest.current?.abort()
    const request = new AbortController()
    sessionRequest.current = request
    void accountJson<User>('/auth/me', { signal: request.signal })
      .then((user) => {
        if (request.signal.aborted) return
        setSession((current) =>
          current.status === 'ready' && current.user?.id === user.id
            ? current
            : { status: 'ready', user },
        )
      })
      .catch((error: unknown) => {
        if (request.signal.aborted) return
        if (isUnauthorized(error)) {
          setSession((current) =>
            current.status === 'ready' && current.user === null ? current : { status: 'ready', user: null },
          )
        } else {
          setSession((current) => current.status === 'ready' ? current : { status: 'error' })
        }
      })
  }, [])

  const refreshSession = useCallback(() => {
    if (!inFlight.current) setSession({ status: 'loading' })
    readSession()
  }, [readSession])

  useEffect(() => {
    const broadcast = typeof BroadcastChannel === 'undefined' ? null : new BroadcastChannel('parkview-auth')
    channel.current = broadcast
    broadcast?.addEventListener('message', (message) => {
      if (message.data === SESSION_CHANGED) refreshSession()
    })
    window.addEventListener('focus', readSession)
    readSession()

    return () => {
      window.removeEventListener('focus', readSession)
      broadcast?.close()
      channel.current = null
      sessionRequest.current?.abort()
    }
  }, [readSession, refreshSession])

  async function changeSession(action: () => Promise<User | null>): Promise<string | null> {
    if (inFlight.current) return null
    inFlight.current = true
    sessionRequest.current?.abort()
    setPending(true)
    try {
      setSession({ status: 'ready', user: await action() })
      channel.current?.postMessage(SESSION_CHANGED)
      recheck.current = true
      return null
    } catch (error) {
      if (isConflict(error)) recheck.current = true
      return error instanceof AccountApiError ? error.message : 'Сервер аккаунтов недоступен. Повторите попытку.'
    } finally {
      inFlight.current = false
      setPending(false)
      if (recheck.current) {
        recheck.current = false
        readSession()
      }
    }
  }

  if (session.status === 'loading') {
    return <p className="empty-state" role="status">Проверяем сессию…</p>
  }
  if (session.status === 'error') {
    return (
      <div className="empty-state">
        <p role="status">Не удалось подключиться к серверу аккаунтов.</p>
        <button type="button" className="btn-primary empty-cta" onClick={refreshSession}>Повторить</button>
      </div>
    )
  }

  const value: AuthContextValue = {
    user: session.user,
    pending,
    login: (body) => changeSession(() => accountJson<User>('/auth/login', { method: 'POST', body })),
    register: (body) => changeSession(() => accountJson<User>('/auth/register', { method: 'POST', body })),
    logout: () => changeSession(async () => {
      await accountRequest('/auth/session', { method: 'DELETE', userId: session.user?.id })
      return null
    }),
    refreshSession,
  }

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}
