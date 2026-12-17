import * as React from 'react'
import { Navigate, Outlet, Route, Routes, useLocation } from 'react-router-dom'
import { SidebarInset, SidebarProvider } from '@/components/ui/sidebar'
import { Skeleton } from '@/components/ui/skeleton'
import { TooltipProvider } from '@/components/ui/tooltip'
import { AppSidebar } from '@/components/layout/AppSidebar'
import { AppHeader } from '@/components/layout/AppHeader'
import { PageTransition } from '@/components/dashboard/MagicPrimitives'
import { AuthProvider, useAuth } from '@/context/AuthContext'

const Overview = React.lazy(() => import('@/pages/Overview'))
const LiveRequests = React.lazy(() => import('@/pages/LiveRequests'))
const RequestDetails = React.lazy(() => import('@/pages/RequestDetails'))
const ModelsHealth = React.lazy(() => import('@/pages/ModelsHealth'))
const BenchmarkAudit = React.lazy(() => import('@/pages/BenchmarkAudit'))
const Security = React.lazy(() => import('@/pages/Security'))
const Playground = React.lazy(() => import('@/pages/Playground'))
const Login = React.lazy(() => import('@/pages/Login'))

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

  if (!isAuthenticated) {
    return <Navigate to="/login" replace />
  }

  return (
    <SidebarProvider>
      <AppSidebar />
      <SidebarInset>
        <AppHeader />
        <main className="flex-1 p-4 md:p-6">
          <PageTransition routeKey={pathname}>
            <React.Suspense fallback={<PageFallback />}>
              <Outlet />
            </React.Suspense>
          </PageTransition>
        </main>
      </SidebarInset>
    </SidebarProvider>
  )
}

export function App() {
  return (
    <AuthProvider>
      <TooltipProvider>
        <React.Suspense fallback={<div className="min-h-screen bg-background" />}>
          <Routes>
            <Route path="/login" element={<Login />} />
            <Route element={<DashboardLayout />}>
              <Route path="/" element={<Overview />} />
              <Route path="/live" element={<LiveRequests />} />
              <Route path="/requests" element={<RequestDetails />} />
              <Route path="/requests/:id" element={<RequestDetails />} />
              <Route path="/models" element={<ModelsHealth />} />
              <Route path="/benchmarks" element={<BenchmarkAudit />} />
              <Route path="/security" element={<Security />} />
              <Route path="/playground" element={<Playground />} />
            </Route>
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
        </React.Suspense>
      </TooltipProvider>
    </AuthProvider>
  )
}

export default App
