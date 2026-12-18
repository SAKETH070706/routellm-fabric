import { useLocation } from 'react-router-dom'
import { SidebarTrigger } from '@/components/ui/sidebar'
import { Separator } from '@/components/ui/separator'

const ROUTE_TITLES: Array<{ match: (path: string) => boolean; title: string; subtitle: string }> = [
  {
    match: (p) => p === '/' || p.startsWith('/about'),
    title: 'About',
    subtitle: 'Intelligent cost-quality LLM routing across live providers',
  },
  {
    match: (p) => p.startsWith('/overview'),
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
    title: 'Gemini Chat',
    subtitle: 'Ask RouteLLM across live models with policy-driven routing',
  },
]

export function AppHeader() {
  const { pathname } = useLocation()
  const isPlayground = pathname.startsWith('/playground')

  const meta =
    ROUTE_TITLES.find((r) => r.match(pathname)) ?? {
      title: 'RouteLLM Fabric',
      subtitle: 'Policy-driven LLM router control plane',
    }

  return (
    <header className="sticky top-0 z-20 flex h-14 shrink-0 items-center gap-3 border-b bg-background/95 px-4 backdrop-blur supports-backdrop-filter:bg-background/80">
      <SidebarTrigger className="-ml-1" />
      {!isPlayground && (
        <>
          <Separator orientation="vertical" className="h-4" />
          <div key={pathname} className="animate-heading-enter min-w-0">
            <h1 className="truncate text-sm font-semibold leading-none">{meta.title}</h1>
            <p className="mt-1 hidden truncate text-xs text-muted-foreground sm:block">
              {meta.subtitle}
            </p>
          </div>
        </>
      )}
    </header>
  )
}
