import { createContext, useContext } from 'react'
import type { LoginRequest, RegisterRequest, User } from '../types'

export type AuthContextValue = {
  user: User | null
  pending: boolean
  login: (body: LoginRequest) => Promise<string | null>
  register: (body: RegisterRequest) => Promise<string | null>
  logout: () => Promise<string | null>
  refreshSession: () => void
}

export const AuthContext = createContext<AuthContextValue | null>(null)

export function useAuth() {
  const ctx = useContext(AuthContext)
  if (!ctx) throw new Error('useAuth must be used within AuthProvider')
  return ctx
}
