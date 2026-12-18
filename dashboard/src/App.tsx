import * as React from 'react'
import { Navigate, Outlet, Route, Routes, useLocation } from 'react-router-dom'
import { SidebarInset, SidebarProvider } from '@/components/ui/sidebar'
import { Skeleton } from '@/components/ui/skeleton'
import { TooltipProvider } from '@/components/ui/tooltip'
import { AppSidebar } from '@/components/layout/AppSidebar'
import { AppHeader } from '@/components/layout/AppHeader'
import { PageTransition } from '@/components/dashboard/MagicPrimitives'
import { AuthProvider, useAuth } from '@/context/AuthContext'
import { PlaygroundProvider } from '@/context/PlaygroundContext'

const Overview = React.lazy(() => import('@/pages/Overview'))
const About = React.lazy(() => import('@/pages/About'))
const LiveRequests = React.lazy(() => import('@/pages/LiveRequests'))
const RequestDetails = React.lazy(() => import('@/pages/RequestDetails'))
const ModelsHealth = React.lazy(() => import('@/pages/ModelsHealth'))
const BenchmarkAudit = React.lazy(() => import('@/pages/BenchmarkAudit'))
const Security = React.lazy(() => import('@/pages/Security'))
const Playground = React.lazy(() => import('@/pages/Playground'))
const Login = React.lazy(() => import('@/pages/Login'))

function AdminRoute({ children }: { children: React.ReactNode }) {
  const { isAdmin } = useAuth()
  if (!isAdmin) {
    return <Navigate to="/about" replace />
  }
  return <>{children}</>
}

function PageFallback() {
  return (
    <div className="space-y-4">
      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <Skeleton className="h-24 rounded-xl" />
        <Skeleton className="h-24 rounded-xl" />
        <Skeleton className="h-24 rounded-xl" />
        <Skeleton className="h-24 rounded-xl" />
      </div>
      <Skeleton className="h-72 rounded-xl" />
    </div>
  )
}

function DashboardLayout() {
  const { isAuthenticated } = useAuth()
  const { pathname } = useLocation()
  const isPlayground = pathname.startsWith('/playground')

  if (!isAuthenticated) {
    return <Navigate to="/login" replace />
  }

  return (
    <PlaygroundProvider>
      <SidebarProvider>
        <AppSidebar />
        <SidebarInset>
          <AppHeader />
          <main className={isPlayground ? 'flex-1 overflow-hidden p-0' : 'flex-1 p-4 md:p-6'}>
            <PageTransition routeKey={pathname}>
              <React.Suspense fallback={<PageFallback />}>
                <Outlet />
              </React.Suspense>
            </PageTransition>
          </main>
        </SidebarInset>
      </SidebarProvider>
    </PlaygroundProvider>
  )
}

class DashboardErrorBoundary extends React.Component<
  { children: React.ReactNode },
  { error: Error | null }
> {
  state: { error: Error | null } = { error: null }

  static getDerivedStateFromError(error: Error) {
    return { error }
  }

  render() {
    if (this.state.error) {
      return (
        <div className="flex min-h-screen items-center justify-center bg-background p-6 text-foreground">
          <div className="max-w-md space-y-2 rounded-xl border bg-card p-6 text-sm shadow-sm">
            <h2 className="font-semibold text-destructive">Dashboard render error</h2>
            <p className="font-mono text-xs text-muted-foreground">{this.state.error.message}</p>
          </div>
        </div>
      )
    }
    return this.props.children
  }
}

export function App() {
  return (
    <DashboardErrorBoundary>
      <AuthProvider>
        <TooltipProvider>
          <React.Suspense fallback={<div className="min-h-screen bg-background" />}>
            <Routes>
              <Route path="/login" element={<Login />} />
              <Route element={<DashboardLayout />}>
                <Route path="/" element={<About />} />
                <Route path="/about" element={<About />} />
                <Route path="/overview" element={<Overview />} />
                <Route path="/playground" element={<Playground />} />
                <Route
                  path="/live"
                  element={
                    <AdminRoute>
                      <LiveRequests />
                    </AdminRoute>
                  }
                />
                <Route
                  path="/requests"
                  element={
                    <AdminRoute>
                      <RequestDetails />
                    </AdminRoute>
                  }
                />
                <Route
                  path="/requests/:id"
                  element={
                    <AdminRoute>
                      <RequestDetails />
                    </AdminRoute>
                  }
                />
                <Route
                  path="/models"
                  element={
                    <AdminRoute>
                      <ModelsHealth />
                    </AdminRoute>
                  }
                />
                <Route
                  path="/benchmarks"
                  element={
                    <AdminRoute>
                      <BenchmarkAudit />
                    </AdminRoute>
                  }
                />
                <Route
                  path="/security"
                  element={
                    <AdminRoute>
                      <Security />
                    </AdminRoute>
                  }
                />
              </Route>
              <Route path="*" element={<Navigate to="/" replace />} />
            </Routes>
          </React.Suspense>
        </TooltipProvider>
      </AuthProvider>
    </DashboardErrorBoundary>
  )
}

export default App
