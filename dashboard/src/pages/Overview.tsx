import * as React from 'react'
import { Link } from 'react-router-dom'
import {
  AlertTriangle,
  ArrowRight,
  Award,
  Clock,
  DollarSign,
  GitBranch,
  Info,
  PiggyBank,
  ShieldAlert,
} from 'lucide-react'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { MetricCard } from '@/components/dashboard/MetricCard'
import { CostComparisonChart, TierMixChart } from '@/components/dashboard/OverviewCharts'
import { ProfileBadge, StatusBadge, TierBadge } from '@/components/dashboard/StatusBadges'
import { fetchOverviewStats, fetchRequests, fetchTimeseries } from '@/lib/api'
import type { OverviewStats, RequestRecordItem, TimeseriesPoint } from '@/types/routellm'
import { cn } from 'cn'

export default function Overview() {
  const [stats, setStats] = React.useState<OverviewStats | null>(null)
  const [series, setSeries] = React.useState<TimeseriesPoint[]>([])
  const [recent, setRecent] = React.useState<RequestRecordItem[]>([])

  React.useEffect(() => {
    let active = true
    Promise.all([fetchOverviewStats(), fetchTimeseries(), fetchRequests()]).then(
      ([s, ts, reqs]) => {
        if (!active) return
        setStats(s)
        setSeries(ts)
        setRecent(reqs.slice(0, 5))
      }
    )
    return () => {
      active = false
    }
  }, [])

  if (!stats) {
    return (
      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-5">
        {Array.from({ length: 5 }).map((_, i) => (
          <Card key={i} className="h-28 animate-pulse bg-muted/40" />
        ))}
      </div>
    )
  }

  return (
    <div className="space-y-6">
      <section aria-label="Key Metrics" className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-5">
        <MetricCard
          label="Cost Saved (24h)"
          value={`$${stats.cost_saved_usd.toFixed(2)}`}
          delta={`-${stats.savings_pct.toFixed(1)}%`}
          deltaTone="positive"
          subtext={`vs $${stats.baseline_spend_usd.toFixed(2)} always-large`}
          icon={PiggyBank}
          accentClass="bg-emerald-500/12 text-emerald-600 dark:text-emerald-400"
        />
        <MetricCard
          label="Actual Routed Spend"
          value={`$${stats.total_spend_usd.toFixed(2)}`}
          subtext={`${stats.total_requests.toLocaleString()} requests`}
          icon={DollarSign}
          accentClass="bg-blue-500/12 text-blue-600 dark:text-blue-400"
        />
        <MetricCard
          label="Verified Quality"
          value={`${(stats.avg_quality * 100).toFixed(1)}%`}
          delta="Tau >= 0.80"
          deltaTone="positive"
          subtext="Objective + Judge"
          icon={Award}
          accentClass="bg-violet-500/12 text-violet-600 dark:text-violet-400"
        />
        <MetricCard
          label="p95 Latency"
          value={`${stats.p95_latency_ms} ms`}
          delta={`${stats.cache_hit_rate_pct.toFixed(1)}% cache`}
          deltaTone="positive"
          subtext="End-to-end SLA"
          icon={Clock}
          accentClass="bg-sky-500/12 text-sky-600 dark:text-sky-400"
        />
        <MetricCard
          label="Fallback Rate"
          value={`${stats.fallback_rate_pct.toFixed(1)}%`}
          delta={`${stats.block_rate_pct.toFixed(1)}% blocked`}
          deltaTone="neutral"
          subtext="Bounded <= 3 hops"
          icon={GitBranch}
          accentClass="bg-amber-500/12 text-amber-600 dark:text-amber-400"
        />
      </section>

      <section aria-label="Cost and Tier Telemetry" className="grid gap-4 lg:grid-cols-3">
        <CostComparisonChart data={series} />
        <TierMixChart data={series} />
      </section>

      <section className="grid gap-4 lg:grid-cols-5">
        <Card className="lg:col-span-2">
          <CardHeader className="flex flex-row items-center justify-between">
            <div>
              <CardTitle>Active Alerts</CardTitle>
              <CardDescription>Drift detector, circuit breakers, and budget guards</CardDescription>
            </div>
            <Badge variant="outline">{stats.active_alerts.length} active</Badge>
          </CardHeader>
          <CardContent className="space-y-3">
            {stats.active_alerts.map((alert) => {
              const Icon =
                alert.severity === 'critical'
                  ? ShieldAlert
                  : alert.severity === 'warning'
                    ? AlertTriangle
                    : Info
              return (
                <div
                  key={alert.id}
                  className={cn(
                    'rounded-lg border p-3 text-xs',
                    alert.severity === 'critical' && 'border-rose-500/30 bg-rose-500/5',
                    alert.severity === 'warning' && 'border-amber-500/30 bg-amber-500/5',
                    alert.severity === 'info' && 'border-border bg-muted/30'
                  )}
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="flex items-center gap-2 font-medium">
                      <Icon
                        className={cn(
                          'size-4 shrink-0',
                          alert.severity === 'critical' && 'text-rose-500',
                          alert.severity === 'warning' && 'text-amber-500',
                          alert.severity === 'info' && 'text-sky-500'
                        )}
                      />
                      <span>{alert.title}</span>
                    </div>
                    <span className="shrink-0 text-[11px] text-muted-foreground">
                      {alert.timestamp}
                    </span>
                  </div>
                  <p className="mt-1.5 text-muted-foreground">{alert.detail}</p>
                  <p className="mt-1.5 font-mono text-[10px] text-muted-foreground">
                    Source: {alert.source}
                  </p>
                </div>
              )
            })}
          </CardContent>
        </Card>

        <Card className="lg:col-span-3">
          <CardHeader className="flex flex-row items-center justify-between">
            <div>
              <CardTitle>Recent Routed Requests</CardTitle>
              <CardDescription>Click any request ID to inspect its full decision trace</CardDescription>
            </div>
            <Link to="/live">
              <Button variant="outline" size="sm" className="gap-1">
                Live Feed
                <ArrowRight className="size-3.5" />
              </Button>
            </Link>
          </CardHeader>
          <CardContent>
            <div className="overflow-x-auto">
              <table className="w-full text-xs">
                <thead>
                  <tr className="border-b text-left text-muted-foreground">
                    <th className="py-2 pr-3 font-medium">Request</th>
                    <th className="py-2 pr-3 font-medium">Profile</th>
                    <th className="py-2 pr-3 font-medium">Model</th>
                    <th className="py-2 pr-3 font-medium">Status</th>
                    <th className="py-2 pr-3 font-medium text-right">Latency</th>
                    <th className="py-2 font-medium text-right">Saved</th>
                  </tr>
                </thead>
                <tbody>
                  {recent.map((req) => (
                    <tr key={req.id} className="border-b last:border-0 hover:bg-muted/40">
                      <td className="py-2.5 pr-3">
                        <Link
                          to={`/requests/${req.id}`}
                          className="font-mono font-medium text-primary hover:underline"
                        >
                          {req.id.slice(0, 14)}
                        </Link>
                        <p className="truncate text-[11px] text-muted-foreground max-w-[180px]">
                          {req.task_class} &middot; d={req.difficulty.toFixed(2)}
                        </p>
                      </td>
                      <td className="py-2.5 pr-3">
                        <ProfileBadge profile={req.profile} />
                      </td>
                      <td className="py-2.5 pr-3">
                        <div className="flex items-center gap-1.5">
                          <span className="font-mono">{req.final_model_id ?? 'blocked'}</span>
                          <TierBadge tier={req.tier} />
                        </div>
                      </td>
                      <td className="py-2.5 pr-3">
                        <StatusBadge status={req.status} />
                      </td>
                      <td className="py-2.5 pr-3 text-right font-mono tabular-nums">
                        {req.latency_ms} ms
                      </td>
                      <td className="py-2.5 text-right font-mono text-emerald-600 dark:text-emerald-400 tabular-nums">
                        ${req.savings_usd.toFixed(5)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </CardContent>
        </Card>
      </section>
    </div>
  )
}
