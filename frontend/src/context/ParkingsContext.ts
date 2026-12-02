import { createContext, useContext } from 'react'
import type { Parking } from '../types'

export type ParkingsState = { parkings: Parking[]; loading: boolean; error: string | null }

export const ParkingsContext = createContext<ParkingsState | null>(null)

export function useParkings() {
  const value = useContext(ParkingsContext)
  if (!value) throw new Error('useParkings must be used within ParkingsProvider')
  return value
}
