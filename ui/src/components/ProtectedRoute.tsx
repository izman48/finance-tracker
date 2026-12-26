import { Navigate, useLocation } from 'react-router-dom'
import { useAuth } from '../hooks/useAuth'
import { ReactNode } from 'react'
import { PageLoading } from './PageLoading'

interface Props {
  children: ReactNode
}

export default function ProtectedRoute({ children }: Props) {
  const { isAuthenticated, isLoading } = useAuth()
  const location = useLocation()

  if (isLoading) {
    return <PageLoading />
  }

  if (!isAuthenticated) {
    // Remember where they were going so login can send them back (see safeReturnPath).
    return <Navigate to="/login" replace state={{ from: location }} />
  }

  return <>{children}</>
}
