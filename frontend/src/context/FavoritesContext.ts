import { createContext, useContext } from 'react'

export type FavoritesState = { ids: string[] | null; pending: boolean; error: string | null }

type FavoritesContextValue = FavoritesState & {
  toggle: (id: string) => Promise<void>
  reload: () => void
}

export const FavoritesContext = createContext<FavoritesContextValue | null>(null)

export function useFavorites() {
  const ctx = useContext(FavoritesContext)
  if (!ctx) throw new Error('useFavorites must be used within FavoritesProvider')
  return ctx
}
