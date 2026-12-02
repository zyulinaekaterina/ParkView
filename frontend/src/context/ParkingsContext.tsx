import { createContext, useContext, useEffect, useState, type ReactNode } from 'react'
import type { Parking } from '../types'

type State = { parkings: Parking[]; loading: boolean; error: string | null }

const context = createContext<State | null>(null)

export function ParkingsProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<State>({ parkings: [], loading: true, error: null })

  useEffect(() => {
    const stop = new AbortController()
    let timer: ReturnType<typeof setTimeout> | undefined

    async function refresh() {
      try {
        const response = await fetch('/api/v1/parkings', {
          signal: AbortSignal.any([stop.signal, AbortSignal.timeout(6000)]),
          cache: 'no-store',
        })
        if (!response.ok) throw new Error('ParkView API is unavailable')
        const parkings: Parking[] = await response.json()
        if (!Array.isArray(parkings)) throw new Error('Invalid ParkView response')
        if (!stop.signal.aborted) setState({ parkings, loading: false, error: null })
      } catch {
        if (!stop.signal.aborted) {
          setState({ parkings: [], loading: false, error: 'Сервер парковок недоступен. Повторяем подключение…' })
        }
      } finally {
        if (!stop.signal.aborted) timer = setTimeout(refresh, 5000)
      }
    }

    void refresh()
    return () => {
      stop.abort()
      clearTimeout(timer)
    }
  }, [])

  return <context.Provider value={state}>{children}</context.Provider>
}

export function useParkings() {
  const value = useContext(context)
  if (!value) throw new Error('useParkings must be used within ParkingsProvider')
  return value
}
