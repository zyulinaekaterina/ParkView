import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import { accountJson, accountRequest, isConflict, isUnauthorized } from '../lib/accountApi'
import type { User } from '../types'
import { useAuth } from './AuthContext'
import { FavoritesContext, type FavoritesState } from './FavoritesContext'

export function FavoritesProvider({ children, user }: { children: ReactNode; user: User }) {
  const { refreshSession } = useAuth()
  const [state, setState] = useState<FavoritesState>({ ids: null, pending: true, error: null })
  const request = useRef<AbortController | null>(null)

  const load = useCallback((controller: AbortController, message: string | null = null) => {
    return accountJson<string[]>('/favorites', { signal: controller.signal, userId: user.id })
      .then((ids) => {
        if (!controller.signal.aborted) setState({ ids, pending: false, error: message })
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return
        if (isUnauthorized(error) || isConflict(error)) refreshSession()
        else setState({ ids: null, pending: false, error: 'Не удалось загрузить избранное.' })
      })
      .finally(() => {
        if (request.current === controller) request.current = null
      })
  }, [refreshSession, user.id])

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
        userId: user.id,
      })
    } catch (error) {
      if (controller.signal.aborted) return
      if (isUnauthorized(error) || isConflict(error)) {
        refreshSession()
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
