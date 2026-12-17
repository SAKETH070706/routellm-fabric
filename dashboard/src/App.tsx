import { Navigate, Outlet, Route, Routes } from 'react-router-dom'
import { SidebarInset, SidebarProvider } from '@/components/ui/sidebar'
import { TooltipProvider } from '@/components/ui/tooltip'
import { AppSidebar } from '@/components/layout/AppSidebar'
import { AppHeader } from '@/components/layout/AppHeader'
import { AuthProvider, useAuth } from '@/context/AuthContext'
import Overview from '@/pages/Overview'
import LiveRequests from '@/pages/LiveRequests'
import RequestDetails from '@/pages/RequestDetails'
import ModelsHealth from '@/pages/ModelsHealth'
import BenchmarkAudit from '@/pages/BenchmarkAudit'
import Security from '@/pages/Security'
import Playground from '@/pages/Playground'
import Login from '@/pages/Login'

function DashboardLayout() {
  const { isAuthenticated } = useAuth()
  if (!isAuthenticated) {
    return <Navigate to="/login" replace />
  }

  return (
    <SidebarProvider>
      <AppSidebar />
      <SidebarInset>
        <AppHeader />
        <main className="flex-1 p-4 md:p-6">
          <Outlet />
        </main>
      </SidebarInset>
    </SidebarProvider>
  )
}

export function App() {
  return (
    <AuthProvider>
      <TooltipProvider>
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
      </TooltipProvider>
    </AuthProvider>
  )
}

export default App
