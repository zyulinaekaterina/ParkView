import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from 'react'
import { accountJson, accountRequest, isUnauthorized } from '../lib/accountApi'
import type { User } from '../types'
import { useAuth } from './AuthContext'

type FavoritesState = { ids: string[] | null; pending: boolean; error: string | null }

type FavoritesContextValue = FavoritesState & {
  toggle: (id: string) => Promise<void>
  reload: () => void
}

const FavoritesContext = createContext<FavoritesContextValue | null>(null)

export function FavoritesProvider({ children, user }: { children: ReactNode; user: User }) {
  const { expireSession } = useAuth()
  const [state, setState] = useState<FavoritesState>({ ids: null, pending: true, error: null })
  const request = useRef<AbortController | null>(null)

  const load = useCallback((controller: AbortController, message: string | null = null) => {
    return accountJson<string[]>('/favorites', { signal: controller.signal })
      .then((ids) => {
        if (!controller.signal.aborted) setState({ ids, pending: false, error: message })
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return
        if (isUnauthorized(error)) expireSession(user)
        else setState({ ids: null, pending: false, error: 'Не удалось загрузить избранное.' })
      })
      .finally(() => {
        if (request.current === controller) request.current = null
      })
  }, [expireSession, user])

  useEffect(() => {
    const controller = new AbortController()
    request.current = controller
    void load(controller)
    return () => {
      request.current?.abort()
      request.current = null
    }
  }, [load])

  function startRequest() {
    if (request.current) return null
    const controller = new AbortController()
    request.current = controller
    setState((current) => ({ ...current, pending: true, error: null }))
    return controller
  }

  function reload() {
    const controller = startRequest()
    if (controller) void load(controller)
  }

  async function toggle(id: string) {
    if (!state.ids) return
    const controller = startRequest()
    if (!controller) return

    let message: string | null = null
    try {
      await accountRequest(`/favorites/${encodeURIComponent(id)}`, {
        method: state.ids.includes(id) ? 'DELETE' : 'PUT',
        signal: controller.signal,
      })
    } catch (error) {
      if (controller.signal.aborted) return
      if (isUnauthorized(error)) {
        expireSession(user)
        return
      }
      message = 'Не удалось подтвердить изменение избранного.'
    }
    if (!controller.signal.aborted) await load(controller, message)
  }

  return (
    <FavoritesContext.Provider value={{ ...state, toggle, reload }}>
      {children}
    </FavoritesContext.Provider>
  )
}

export function useFavorites() {
  const ctx = useContext(FavoritesContext)
  if (!ctx) throw new Error('useFavorites must be used within FavoritesProvider')
  return ctx
}
