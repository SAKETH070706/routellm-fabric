import { Link, useLocation } from 'react-router-dom'
import {
  Activity,
  BarChart3,
  Cpu,
  FlaskConical,
  LayoutDashboard,
  LogOut,
  ShieldCheck,
  Sparkles,
  TerminalSquare,
} from 'lucide-react'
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
import { Badge } from '@/components/ui/badge'
import { useAuth } from '@/context/AuthContext'

interface NavItem {
  title: string
  to: string
  icon: typeof LayoutDashboard
  badge?: string
  adminOnly?: boolean
}

const CORE_NAV: NavItem[] = [
  { title: 'Overview', to: '/', icon: LayoutDashboard },
  { title: 'Live Requests', to: '/live', icon: Activity, badge: 'WS' },
  { title: 'Request Trace', to: '/requests/req_9f2a8c41b01e', icon: TerminalSquare },
  { title: 'Models & Health', to: '/models', icon: Cpu },
]

const GOVERNANCE_NAV: NavItem[] = [
  { title: 'Benchmark & Audit', to: '/benchmarks', icon: BarChart3 },
  { title: 'Security & Ledger', to: '/security', icon: ShieldCheck },
  { title: 'Playground', to: '/playground', icon: FlaskConical },
]

export function AppSidebar() {
  const { pathname } = useLocation()
  const { user, logout } = useAuth()

  const isActiveRoute = (to: string) => {
    if (to === '/') return pathname === '/'
    if (to.startsWith('/requests/')) return pathname.startsWith('/requests')
    return pathname === to || pathname.startsWith(`${to}/`)
  }

  return (
    <Sidebar collapsible="icon" variant="sidebar">
      <SidebarHeader className="px-3 py-3">
        <SidebarMenu>
          <SidebarMenuItem>
            <SidebarMenuButton
              size="lg"
              render={<Link to="/" />}
              tooltip="RouteLLM Fabric"
            >
              <div className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-primary text-primary-foreground shadow-xs">
                <Sparkles className="size-4" />
              </div>
              <div className="grid flex-1 text-left text-sm leading-tight">
                <span className="truncate font-semibold tracking-tight">RouteLLM Fabric</span>
                <span className="truncate text-xs text-muted-foreground">Control Plane v1.0</span>
              </div>
            </SidebarMenuButton>
          </SidebarMenuItem>
        </SidebarMenu>
      </SidebarHeader>

      <SidebarSeparator />

      <SidebarContent>
        <SidebarGroup>
          <SidebarGroupLabel>Observability</SidebarGroupLabel>
          <SidebarGroupContent>
            <SidebarMenu>
              {CORE_NAV.map((item) => {
                const Icon = item.icon
                const active = isActiveRoute(item.to)
                return (
                  <SidebarMenuItem key={item.to}>
                    <SidebarMenuButton
                      isActive={active}
                      tooltip={item.title}
                      render={<Link to={item.to} />}
                    >
                      <Icon className="size-4" />
                      <span>{item.title}</span>
                    </SidebarMenuButton>
                    {item.badge && (
                      <SidebarMenuBadge className="bg-emerald-500/10 text-emerald-600 dark:text-emerald-400">
                        {item.badge}
                      </SidebarMenuBadge>
                    )}
                  </SidebarMenuItem>
                )
              })}
            </SidebarMenu>
          </SidebarGroupContent>
        </SidebarGroup>

        <SidebarGroup>
          <SidebarGroupLabel>Audit &amp; Testing</SidebarGroupLabel>
          <SidebarGroupContent>
            <SidebarMenu>
              {GOVERNANCE_NAV.map((item) => {
                const Icon = item.icon
                const active = isActiveRoute(item.to)
                return (
                  <SidebarMenuItem key={item.to}>
                    <SidebarMenuButton
                      isActive={active}
                      tooltip={item.title}
                      render={<Link to={item.to} />}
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
      </SidebarContent>

      <SidebarSeparator />

      <SidebarFooter className="p-3">
        <div className="flex items-center justify-between gap-2 rounded-lg border bg-card px-2.5 py-2 group-data-[collapsible=icon]:hidden">
          <div className="min-w-0">
            <p className="truncate text-xs font-medium">{user?.name ?? 'Guest'}</p>
            <div className="mt-0.5 flex items-center gap-1.5">
              <Badge variant="secondary" className="h-4 px-1.5 text-[10px] uppercase">
                {user?.role ?? 'viewer'}
              </Badge>
              <span className="truncate text-[11px] text-muted-foreground">
                {user?.tenantId ?? 'default'}
              </span>
            </div>
          </div>
          <Link
            to="/login"
            onClick={() => logout()}
            title="Switch account / Sign out"
            className="inline-flex size-7 shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
          >
            <LogOut className="size-3.5" />
          </Link>
        </div>
      </SidebarFooter>

      <SidebarRail />
    </Sidebar>
  )
}
