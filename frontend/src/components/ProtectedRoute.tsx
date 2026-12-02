import { Navigate, Outlet } from 'react-router-dom'
import { useAuth } from '../context/AuthContext'
import { FavoritesProvider } from '../context/FavoritesProvider'

export function ProtectedRoute() {
  const { user } = useAuth()
  if (!user) return <Navigate to="/login" replace />
  return (
    <FavoritesProvider key={user.id} user={user}>
      <Outlet />
    </FavoritesProvider>
  )
}
