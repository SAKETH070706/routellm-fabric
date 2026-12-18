import { useLocation, useNavigate } from 'react-router-dom'
import { ChevronDown, LogOut, Moon, Radio, Shield, Sun, UserCheck } from 'lucide-react'
import { SidebarTrigger } from '@/components/ui/sidebar'
import { Separator } from '@/components/ui/separator'
import { Badge } from '@/components/ui/badge'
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
import { useAuth } from '@/context/AuthContext'
import { IS_LIVE_API_CONFIGURED } from '@/lib/api'

const ROUTE_TITLES: Array<{ match: (path: string) => boolean; title: string; subtitle: string }> = [
  {
    match: (p) => p === '/',
    title: 'Overview',
    subtitle: 'Requests, latency SLAs, cost efficiency, provider health, and routing activity',
  },
  {
    match: (p) => p.startsWith('/live'),
    title: 'Live Requests',
    subtitle: 'Real-time gateway telemetry stream with status, model, and tier filters',
  },
  {
    match: (p) => p.startsWith('/requests'),
    title: 'Request Trace',
    subtitle: 'Decision trace, candidate scoring, hard-filter rejections, hops, and sync gate results',
  },
  {
    match: (p) => p.startsWith('/models'),
    title: 'Models & Health',
    subtitle: 'Circuit breakers, latency SLAs, Bayesian capability heatmap, and EWMA drift events',
  },
  {
    match: (p) => p.startsWith('/benchmarks'),
    title: 'Benchmark & Audit',
    subtitle: 'Cost-versus-quality Pareto frontier, latency comparison, and per-category breakdown',
  },
  {
    match: (p) => p.startsWith('/security'),
    title: 'Security & Ledger',
    subtitle: 'Guard-In blocks, tenant budget burn, rate limits, and SHA-256 ledger verification',
  },
  {
    match: (p) => p.startsWith('/playground'),
    title: 'Playground',
    subtitle: 'Test prompts across policy profiles and inspect live route explainability',
  },
]

export function AppHeader() {
  const { pathname } = useLocation()
  const navigate = useNavigate()
  const { user, theme, toggleTheme, logout } = useAuth()

  const meta =
    ROUTE_TITLES.find((r) => r.match(pathname)) ?? {
      title: 'RouteLLM Fabric',
      subtitle: 'Policy-driven LLM router control plane',
    }

  return (
    <header className="sticky top-0 z-20 flex h-14 shrink-0 items-center justify-between gap-4 border-b bg-background/95 px-4 backdrop-blur supports-backdrop-filter:bg-background/80">
      <div className="flex min-w-0 items-center gap-3">
        <SidebarTrigger className="-ml-1" />
        <Separator orientation="vertical" className="h-4" />
        <div key={pathname} className="animate-heading-enter min-w-0">
          <h1 className="truncate text-sm font-semibold leading-none">{meta.title}</h1>
          <p className="mt-1 hidden truncate text-xs text-muted-foreground sm:block">
            {meta.subtitle}
          </p>
        </div>
      </div>

      <div className="flex shrink-0 items-center gap-2">
        <Badge
          variant="outline"
          title={
            IS_LIVE_API_CONFIGURED
              ? 'Connected to live RouteLLM Fabric FastAPI gateway'
              : 'Showing deterministic demo telemetry (set VITE_API_BASE_URL for live gateway)'
          }
          className={
            IS_LIVE_API_CONFIGURED
              ? 'hidden gap-1.5 border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 md:inline-flex'
              : 'hidden gap-1.5 border-blue-500/30 bg-blue-500/10 text-blue-700 dark:text-blue-300 md:inline-flex'
          }
        >
          <Radio className="size-3" />
          {IS_LIVE_API_CONFIGURED ? 'Live Gateway · r1.0' : 'Demo Telemetry · r1.0'}
        </Badge>

        <Button
          variant="ghost"
          size="icon-sm"
          onClick={toggleTheme}
          aria-label="Toggle color theme"
          title={theme === 'dark' ? 'Switch to light mode' : 'Switch to dark mode'}
        >
          {theme === 'dark' ? <Sun className="size-4" /> : <Moon className="size-4" />}
        </Button>

        <DropdownMenu>
          <DropdownMenuTrigger
            render={
              <Button variant="outline" size="sm" className="gap-1.5">
                <UserCheck className="size-3.5" />
                <span className="hidden sm:inline">{user?.email ?? 'Sign In'}</span>
                <ChevronDown className="size-3 text-muted-foreground" />
              </Button>
            }
          />
          <DropdownMenuContent align="end" className="w-56">
            <DropdownMenuGroup>
              <DropdownMenuLabel>Session</DropdownMenuLabel>
              <div className="px-2 py-1 text-xs">
                <p className="font-medium">{user?.name ?? 'Guest'}</p>
                <p className="text-muted-foreground">
                  Role: <span className="font-mono uppercase">{user?.role ?? 'viewer'}</span> &middot;{' '}
                  {user?.tenantId ?? 'default'}
                </p>
              </div>
            </DropdownMenuGroup>
            <DropdownMenuSeparator />
            <DropdownMenuItem onClick={() => navigate('/security')}>
              <Shield className="size-3.5" />
              Security &amp; Ledger
            </DropdownMenuItem>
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
      </div>
    </header>
  )
}
