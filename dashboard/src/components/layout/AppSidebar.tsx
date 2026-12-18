import { Link, useLocation, useNavigate } from 'react-router-dom'
import {
  Activity,
  BarChart3,
  ChevronsUpDown,
  Cpu,
  Info,
  LayoutDashboard,
  LogOut,
  Moon,
  Shield,
  ShieldCheck,
  Sparkles,
  Sun,
  TerminalSquare,
  UserCheck,
} from 'lucide-react'
import { Button } from '@/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import {
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarGroup,
  SidebarGroupContent,
  SidebarGroupLabel,
  SidebarHeader,
  SidebarMenu,
  SidebarMenuBadge,
  SidebarMenuButton,
  SidebarMenuItem,
  SidebarRail,
  SidebarSeparator,
} from '@/components/ui/sidebar'
import { useAuth } from '@/context/AuthContext'
import { cn } from 'cn'

interface NavItem {
  title: string
  to: string
  icon: typeof LayoutDashboard
  badge?: string
}

const USER_NAV: NavItem[] = [
  { title: 'About', to: '/about', icon: Info },
  { title: 'Chat', to: '/playground', icon: Sparkles },
  { title: 'Overview', to: '/overview', icon: LayoutDashboard },
]

const ADMIN_NAV: NavItem[] = [
  { title: 'Live Requests', to: '/live', icon: Activity, badge: 'LIVE' },
  { title: 'Request Trace', to: '/requests', icon: TerminalSquare },
  { title: 'Models & Health', to: '/models', icon: Cpu },
  { title: 'Benchmark & Audit', to: '/benchmarks', icon: BarChart3 },
  { title: 'Security & Ledger', to: '/security', icon: ShieldCheck },
]

const ROUTE_PRELOADERS: Record<string, () => Promise<unknown>> = {
  '/overview': () => import('@/pages/Overview'),
  '/about': () => import('@/pages/About'),
  '/live': () => import('@/pages/LiveRequests'),
  '/requests': () => import('@/pages/RequestDetails'),
  '/models': () => import('@/pages/ModelsHealth'),
  '/benchmarks': () => import('@/pages/BenchmarkAudit'),
  '/security': () => import('@/pages/Security'),
  '/playground': () => import('@/pages/Playground'),
}

function prefetchRoute(to: string) {
  const loader = ROUTE_PRELOADERS[to]
  if (loader) {
    void loader()
  }
}

export function AppSidebar() {
  const { pathname } = useLocation()
  const navigate = useNavigate()
  const { user, isAdmin, theme, toggleTheme, switchRole, logout } = useAuth()

  const isActiveRoute = (to: string) => {
    if (to === '/about') return pathname === '/' || pathname === '/about'
    if (to === '/requests') return pathname.startsWith('/requests')
    return pathname === to || pathname.startsWith(`${to}/`)
  }

  return (
    <Sidebar collapsible="icon" variant="sidebar">
      <SidebarHeader className="px-3 py-3">
        <SidebarMenu>
          <SidebarMenuItem>
            <SidebarMenuButton size="lg" render={<Link to="/about" />} tooltip="RouteLLM Fabric">
              <div className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-primary text-primary-foreground shadow-xs transition-transform group-hover/menu-button:scale-105">
                <Sparkles className="size-4" />
              </div>
              <div className="grid flex-1 text-left text-sm leading-tight">
                <span className="truncate font-semibold tracking-tight">RouteLLM Fabric</span>
              </div>
            </SidebarMenuButton>
          </SidebarMenuItem>
        </SidebarMenu>
      </SidebarHeader>

      <SidebarSeparator />

      <SidebarContent>
        <SidebarGroup>
          <SidebarGroupLabel>Workspace</SidebarGroupLabel>
          <SidebarGroupContent>
            <SidebarMenu>
              {USER_NAV.map((item) => {
                const Icon = item.icon
                const active = isActiveRoute(item.to)
                return (
                  <SidebarMenuItem key={item.to}>
                    <SidebarMenuButton
                      isActive={active}
                      tooltip={item.title}
                      render={<Link to={item.to} />}
                      onMouseEnter={() => prefetchRoute(item.to)}
                      onFocus={() => prefetchRoute(item.to)}
                      className={cn(
                        'relative rounded-full transition-all duration-150',
                        active &&
                          'bg-primary/14 font-medium text-primary hover:bg-primary/18 hover:text-primary'
                      )}
                    >
                      <Icon className="size-4" />
                      <span>{item.title}</span>
                    </SidebarMenuButton>
                  </SidebarMenuItem>
                )
              })}
            </SidebarMenu>
          </SidebarGroupContent>
        </SidebarGroup>

        {isAdmin && (
          <SidebarGroup>
            <SidebarGroupLabel>Admin Setup</SidebarGroupLabel>
            <SidebarGroupContent>
              <SidebarMenu>
                {ADMIN_NAV.map((item) => {
                  const Icon = item.icon
                  const active = isActiveRoute(item.to)
                  return (
                    <SidebarMenuItem key={item.to}>
                      <SidebarMenuButton
                        isActive={active}
                        tooltip={item.title}
                        render={<Link to={item.to} />}
                        onMouseEnter={() => prefetchRoute(item.to)}
                        onFocus={() => prefetchRoute(item.to)}
                        className={cn(
                          'relative rounded-full transition-all duration-150',
                          active &&
                            'bg-primary/14 font-medium text-primary hover:bg-primary/18 hover:text-primary'
                        )}
                      >
                        <Icon className="size-4" />
                        <span>{item.title}</span>
                      </SidebarMenuButton>
                      {item.badge && (
                        <SidebarMenuBadge className="bg-primary/15 text-[10px] font-semibold text-primary">
                          {item.badge}
                        </SidebarMenuBadge>
                      )}
                    </SidebarMenuItem>
                  )
                })}
              </SidebarMenu>
            </SidebarGroupContent>
          </SidebarGroup>
        )}
      </SidebarContent>

      <SidebarSeparator />

      <SidebarFooter className="space-y-2 p-3">
        <div className="flex items-center justify-end gap-2 group-data-[collapsible=icon]:justify-center">
          <Button
            variant="ghost"
            size="icon-sm"
            onClick={toggleTheme}
            aria-label="Toggle color theme"
            title={theme === 'dark' ? 'Switch to light mode' : 'Switch to dark mode'}
            className="size-7 shrink-0"
          >
            {theme === 'dark' ? <Sun className="size-4" /> : <Moon className="size-4" />}
          </Button>
        </div>

        <DropdownMenu>
          <DropdownMenuTrigger
            render={
              <button
                type="button"
                className="flex w-full items-center justify-between gap-2 rounded-lg border bg-card px-2.5 py-2 text-left transition-colors hover:border-primary/40 group-data-[collapsible=icon]:justify-center group-data-[collapsible=icon]:p-1.5"
              >
                <div className="flex min-w-0 items-center gap-2">
                  <UserCheck className="size-4 shrink-0 text-primary" />
                  <div className="min-w-0 group-data-[collapsible=icon]:hidden">
                    <p className="truncate text-xs font-medium">{user?.email ?? 'Sign In'}</p>
                  </div>
                </div>
                <ChevronsUpDown className="size-3.5 shrink-0 text-muted-foreground group-data-[collapsible=icon]:hidden" />
              </button>
            }
          />
          <DropdownMenuContent side="top" align="start" className="w-56">
            <DropdownMenuGroup>
              <DropdownMenuLabel>Session</DropdownMenuLabel>
              <div className="px-2 py-1 text-xs">
                <p className="font-medium">{user?.name ?? 'Guest'}</p>
                <p className="text-muted-foreground">
                  Role: <span className="font-mono uppercase">{isAdmin ? 'admin' : 'user'}</span>{' '}
                  &middot; {user?.tenantId ?? 'default'}
                </p>
              </div>
            </DropdownMenuGroup>
            <DropdownMenuSeparator />
            <DropdownMenuItem
              onClick={() => {
                const nextRole = isAdmin ? 'viewer' : 'admin'
                switchRole(nextRole)
                if (
                  nextRole !== 'admin' &&
                  !['/', '/about', '/overview', '/playground'].includes(pathname)
                ) {
                  navigate('/about')
                }
              }}
            >
              <UserCheck className="size-3.5" />
              {isAdmin ? 'Switch to User View' : 'Switch to Admin Setup'}
            </DropdownMenuItem>
            {isAdmin && (
              <DropdownMenuItem onClick={() => navigate('/security')}>
                <Shield className="size-3.5" />
                Security &amp; Ledger
              </DropdownMenuItem>
            )}
            <DropdownMenuItem
              variant="destructive"
              onClick={() => {
                logout()
                navigate('/login')
              }}
            >
              <LogOut className="size-3.5" />
              Switch Account / Sign Out
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </SidebarFooter>

      <SidebarRail />
    </Sidebar>
  )
}
