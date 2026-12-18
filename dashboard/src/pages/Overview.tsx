import * as React from 'react'
import { Link } from 'react-router-dom'
import {
  Activity,
  AlertTriangle,
  ArrowRight,
  Award,
  CheckCircle2,
  Clock,
  Coins,
  Cpu,
  DatabaseZap,
  DollarSign,
  GitBranch,
  Info,
  Server,
  ShieldAlert,
  ShieldCheck,
  Wallet,
} from 'lucide-react'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { MetricCard } from '@/components/dashboard/MetricCard'
import { DecisionTracePanel } from '@/components/dashboard/DecisionTracePanel'
import { ShineBorder } from '@/components/dashboard/MagicPrimitives'
import { NumberTicker } from '@/components/dashboard/NumberTicker'
import { CostComparisonChart, TierMixChart } from '@/components/dashboard/OverviewCharts'
import { useAuth } from '@/context/AuthContext'
import { usePlaygroundControls } from '@/context/PlaygroundContext'
import {
  BreakerBadge,
  ProfileBadge,
  StatusBadge,
  TierBadge,
} from '@/components/dashboard/StatusBadges'
import {
  fetchModelsHealth,
  fetchOverviewStats,
  fetchRequestDetail,
  fetchRequests,
  fetchSecuritySummary,
  fetchTimeseries,
  IS_LIVE_API_CONFIGURED,
} from '@/lib/api'
import type {
  ModelHealthItem,
  OverviewStats,
  PlaygroundExplainResponse,
  RequestRecordItem,
  SecuritySummary,
  TimeseriesPoint,
} from '@/types/routellm'
import { cn } from 'cn'

function computeHalfDeltaPct(values: number[]): number | null {
  if (values.length < 2) return null
  const mid = Math.floor(values.length / 2)
  const firstHalf = values.slice(0, mid)
  const secondHalf = values.slice(mid)
  const avg1 = firstHalf.reduce((a, b) => a + b, 0) / Math.max(1, firstHalf.length)
  const avg2 = secondHalf.reduce((a, b) => a + b, 0) / Math.max(1, secondHalf.length)
  if (avg1 === 0) return null
  return ((avg2 - avg1) / avg1) * 100
}

export default function Overview() {
  const { isAdmin } = useAuth()
  const { latestTrace } = usePlaygroundControls()
  const [stats, setStats] = React.useState<OverviewStats | null>(null)
  const [series, setSeries] = React.useState<TimeseriesPoint[]>([])
  const [recent, setRecent] = React.useState<RequestRecordItem[]>([])
  const [models, setModels] = React.useState<ModelHealthItem[]>([])
  const [security, setSecurity] = React.useState<SecuritySummary | null>(null)
  const [fallbackTrace, setFallbackTrace] = React.useState<PlaygroundExplainResponse | null>(null)

  React.useEffect(() => {
    let active = true
    Promise.all([
      fetchOverviewStats(),
      fetchTimeseries(),
      fetchRequests(),
      fetchModelsHealth(),
      fetchSecuritySummary(),
    ]).then(async ([s, ts, reqs, mh, sec]) => {
      if (!active) return
      setStats(s)
      setSeries(ts)
      setRecent(reqs.slice(0, 6))
      setModels(mh.models)
      setSecurity(sec)

      if (!latestTrace && reqs[0]) {
        const detail = await fetchRequestDetail(reqs[0].id)
        if (!active || !detail) return
        setFallbackTrace({
          request_id: detail.id,
          answer: detail.response_preview,
          meta: {
            decision_id: detail.decision.decision_id,
            model_id: detail.final_model_id ?? detail.decision.chosen_model_id ?? 'none',
            tier: detail.tier ?? 'S',
            cost_usd: detail.cost_usd,
            baseline_cost_usd: detail.baseline_cost_usd,
            savings_usd: detail.savings_usd,
            latency_ms: detail.latency_ms,
            hops: detail.hops,
            cache_hit: detail.cache_hit,
            flags: detail.flags,
            tools_used: detail.tools_used,
          },
          analysis: detail.analysis,
          decision: detail.decision,
        })
      }
    })
    return () => {
      active = false
    }
  }, [latestTrace])

  const activeTrace = latestTrace ?? fallbackTrace

  const providerSummary = React.useMemo(() => {
    const grouped = new Map<
      string,
      {
        provider: string
        models: number
        enabled: number
        openBreakers: number
        halfOpenBreakers: number
        avgP50: number
      }
    >()

    for (const m of models) {
      const existing = grouped.get(m.provider) ?? {
        provider: m.provider,
        models: 0,
        enabled: 0,
        openBreakers: 0,
        halfOpenBreakers: 0,
        avgP50: 0,
      }
      existing.models += 1
      if (m.enabled) existing.enabled += 1
      if (m.breaker_state === 'open') existing.openBreakers += 1
      if (m.breaker_state === 'half_open') existing.halfOpenBreakers += 1
      existing.avgP50 += m.p50_latency_ms
      grouped.set(m.provider, existing)
    }

    return Array.from(grouped.values()).map((g) => ({
      ...g,
      avgP50: Math.round(g.avgP50 / Math.max(1, g.models)),
    }))
  }, [models])

  if (!stats) {
    return (
      <div className="space-y-6">
        <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2 lg:grid-cols-4">
          {Array.from({ length: 12 }).map((_, i) => (
            <Card key={i} className="py-3">
              <CardContent className="space-y-2.5">
                <div className="flex items-center justify-between">
                  <Skeleton className="size-8 rounded-lg" />
                  <Skeleton className="size-8 rounded-full" />
                </div>
                <Skeleton className="h-3 w-24" />
                <Skeleton className="h-6 w-24" />
                <Skeleton className="h-3 w-32" />
              </CardContent>
            </Card>
          ))}
        </div>
        <div className="grid gap-4 lg:grid-cols-3">
          <Skeleton className="h-[340px] lg:col-span-2" />
          <Skeleton className="h-[340px]" />
        </div>
      </div>
    )
  }

  const hasCriticalAlert = stats.active_alerts.some((a) => a.severity === 'critical')

  // Derived metrics computed strictly from fetched API state
  const successfulRequests = Math.round(stats.total_requests * (stats.success_rate_pct / 100))
  const tokensPerReq =
    stats.total_requests > 0 ? Math.round(stats.total_tokens_24h / stats.total_requests) : 0

  const reqHalfDelta = computeHalfDeltaPct(series.map((p) => p.requests))
  const latHalfDelta = computeHalfDeltaPct(series.map((p) => p.avg_latency_ms))

  const enabledModels = models.filter((m) => m.enabled).length
  const totalModels = models.length
  const closedBreakers = models.filter((m) => m.enabled && m.breaker_state === 'closed').length

  const totalCallsAcrossModels = models.reduce((acc, m) => acc + m.calls_24h, 0)
  const weightedUpstreamErrorPct =
    totalCallsAcrossModels > 0
      ? models.reduce((acc, m) => acc + m.error_rate_pct * m.calls_24h, 0) /
        totalCallsAcrossModels
      : null

  const totalBudgetUsd = security
    ? security.tenants.reduce((acc, t) => acc + t.daily_budget_usd, 0)
    : 0
  const totalSpentUsd = security
    ? security.tenants.reduce((acc, t) => acc + t.spent_today_usd, 0)
    : 0
  const budgetUtilPct = totalBudgetUsd > 0 ? (totalSpentUsd / totalBudgetUsd) * 100 : null

  const qualityDeltaVsFloor = (stats.avg_quality - 0.8) * 100
  const asrReductionPct =
    security && security.redteam_asr_before_pct > 0
      ? ((security.redteam_asr_before_pct - security.redteam_asr_after_pct) /
          security.redteam_asr_before_pct) *
        100
      : null

  return (
    <div className="space-y-6">
      {!IS_LIVE_API_CONFIGURED && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-primary/25 bg-card px-3.5 py-2 text-xs text-muted-foreground">
          <span>
            Displaying deterministic demo telemetry matching{' '}
            <span className="font-mono text-foreground">config/models.yaml</span> and{' '}
            <span className="font-mono text-foreground">config/policies.yaml</span>.
          </span>
          <Link to="/playground" className="font-medium text-primary hover:underline">
            Test live routing in Playground &rarr;
          </Link>
        </div>
      )}

      {/* Compact 4-cards-per-row accent-border KPI analytics grid */}
      <section aria-label="Key Metrics">
        <div className="grid auto-rows-fr grid-cols-1 gap-3.5 sm:grid-cols-2 lg:grid-cols-4">
          <MetricCard
            variant="accent-border"
            rowTheme="cyan"
            label="Total Requests"
            value={stats.total_requests.toLocaleString()}
            numericValue={stats.total_requests}
            subtext="24h routed & screened volume"
            gaugePercent={Math.min(100, (stats.total_requests / 20_000) * 100)}
            trendDirection={reqHalfDelta !== null && reqHalfDelta >= 0 ? 'up' : 'down'}
            delta={
              reqHalfDelta !== null
                ? `${reqHalfDelta >= 0 ? '+' : ''}${reqHalfDelta.toFixed(1)}%`
                : '—'
            }
            deltaTone={
              reqHalfDelta === null
                ? 'neutral'
                : reqHalfDelta >= 0
                  ? 'positive'
                  : 'negative'
            }
            comparisonLabel="2nd vs 1st half (24h)"
            icon={Activity}
          />

          <MetricCard
            variant="accent-border"
            rowTheme="cyan"
            label="Successful Requests"
            value={successfulRequests.toLocaleString()}
            numericValue={successfulRequests}
            subtext="Passed Guard-In & sync gate"
            gaugePercent={stats.success_rate_pct}
            trendDirection="up"
            delta={`${stats.success_rate_pct.toFixed(1)}%`}
            deltaTone="positive"
            comparisonLabel={`of ${stats.total_requests.toLocaleString()} requests`}
            icon={CheckCircle2}
          />

          <MetricCard
            variant="accent-border"
            rowTheme="cyan"
            label="Average Latency"
            value={`${stats.avg_latency_ms} ms`}
            numericValue={stats.avg_latency_ms}
            suffix=" ms"
            subtext={`p95 latency: ${stats.p95_latency_ms} ms`}
            gaugePercent={Math.max(0, Math.min(100, 100 - (stats.avg_latency_ms / 1000) * 100))}
            trendDirection={latHalfDelta !== null && latHalfDelta <= 0 ? 'down' : 'up'}
            delta={
              latHalfDelta !== null
                ? `${latHalfDelta >= 0 ? '+' : ''}${latHalfDelta.toFixed(1)}%`
                : '—'
            }
            deltaTone={
              latHalfDelta === null
                ? 'neutral'
                : latHalfDelta <= 0
                  ? 'positive'
                  : 'negative'
            }
            comparisonLabel="vs 1,000 ms SLA"
            icon={Clock}
          />

          <MetricCard
            variant="accent-border"
            rowTheme="cyan"
            label="Total Token Usage"
            value={`${(stats.total_tokens_24h / 1_000_000).toFixed(2)}M`}
            numericValue={stats.total_tokens_24h / 1_000_000}
            decimals={2}
            suffix="M"
            subtext={`~${tokensPerReq.toLocaleString()} tokens per request`}
            gaugePercent={Math.min(100, (stats.total_tokens_24h / 10_000_000) * 100)}
            trendDirection="up"
            delta={`${tokensPerReq.toLocaleString()} avg`}
            deltaTone="neutral"
            comparisonLabel="24h input + output"
            icon={Coins}
          />

          <MetricCard
            variant="accent-border"
            rowTheme="violet"
            label="Total Cost"
            value={`$${stats.total_spend_usd.toFixed(2)}`}
            numericValue={stats.total_spend_usd}
            decimals={2}
            prefix="$"
            subtext={`Saved $${stats.cost_saved_usd.toFixed(2)} vs always-large`}
            gaugePercent={Math.max(0, Math.min(100, 100 - stats.savings_pct))}
            trendDirection="down"
            delta={`-${stats.savings_pct.toFixed(1)}%`}
            deltaTone="positive"
            comparisonLabel={`vs $${stats.baseline_spend_usd.toFixed(2)} baseline`}
            icon={DollarSign}
          />

          <MetricCard
            variant="accent-border"
            rowTheme="violet"
            label="Cache Hit Rate"
            value={`${stats.cache_hit_rate_pct.toFixed(1)}%`}
            numericValue={stats.cache_hit_rate_pct}
            decimals={1}
            suffix="%"
            subtext="Semantic cache threshold 0.97"
            gaugePercent={stats.cache_hit_rate_pct}
            trendDirection="up"
            delta={`${Math.round((stats.total_requests * stats.cache_hit_rate_pct) / 100).toLocaleString()} hits`}
            deltaTone="positive"
            comparisonLabel="zero-cost replies"
            icon={DatabaseZap}
          />

          <MetricCard
            variant="accent-border"
            rowTheme="violet"
            label="Active Models"
            value={totalModels > 0 ? `${enabledModels} / ${totalModels}` : 'Unavailable'}
            subtext={
              totalModels > 0
                ? `${closedBreakers} healthy closed breakers`
                : 'Model registry unavailable'
            }
            gaugePercent={totalModels > 0 ? (enabledModels / totalModels) * 100 : null}
            trendDirection={closedBreakers === enabledModels ? 'up' : 'down'}
            delta={totalModels > 0 ? `${closedBreakers} healthy` : '—'}
            deltaTone={
              totalModels === 0
                ? 'neutral'
                : closedBreakers === enabledModels
                  ? 'positive'
                  : 'negative'
            }
            comparisonLabel={totalModels > 0 ? `of ${totalModels} configured` : 'no registry'}
            icon={Server}
          />

          <MetricCard
            variant="accent-border"
            rowTheme="violet"
            label="Routing Accuracy"
            value={`${(stats.avg_quality * 100).toFixed(1)}%`}
            numericValue={stats.avg_quality * 100}
            decimals={1}
            suffix="%"
            subtext="Objective + async judge score"
            gaugePercent={stats.avg_quality * 100}
            trendDirection={qualityDeltaVsFloor >= 0 ? 'up' : 'down'}
            delta={`${qualityDeltaVsFloor >= 0 ? '+' : ''}${qualityDeltaVsFloor.toFixed(1)}%`}
            deltaTone={qualityDeltaVsFloor >= 0 ? 'positive' : 'negative'}
            comparisonLabel="vs 80.0% balanced floor"
            icon={Award}
          />

          <MetricCard
            variant="accent-border"
            rowTheme="amber"
            label="Fallback Rate"
            value={`${stats.fallback_rate_pct.toFixed(1)}%`}
            numericValue={stats.fallback_rate_pct}
            decimals={1}
            suffix="%"
            subtext="Bounded <= 3 lateral/upward hops"
            gaugePercent={Math.min(100, stats.fallback_rate_pct * 10)}
            trendDirection={stats.fallback_rate_pct <= 5 ? 'down' : 'up'}
            delta={`${stats.fallback_rate_pct.toFixed(1)}%`}
            deltaTone={stats.fallback_rate_pct <= 5 ? 'positive' : 'negative'}
            comparisonLabel="within 5.0% target"
            icon={GitBranch}
          />

          <MetricCard
            variant="accent-border"
            rowTheme="amber"
            label="Error Rate"
            value={
              weightedUpstreamErrorPct !== null
                ? `${weightedUpstreamErrorPct.toFixed(1)}%`
                : 'Unavailable'
            }
            numericValue={weightedUpstreamErrorPct ?? undefined}
            decimals={1}
            suffix="%"
            subtext="Call-weighted upstream error rate"
            gaugePercent={
              weightedUpstreamErrorPct !== null ? Math.min(100, weightedUpstreamErrorPct * 5) : null
            }
            trendDirection={
              weightedUpstreamErrorPct !== null && weightedUpstreamErrorPct <= 2 ? 'down' : 'up'
            }
            delta={
              weightedUpstreamErrorPct !== null
                ? `${(100 - stats.success_rate_pct).toFixed(1)}% non-OK`
                : '—'
            }
            deltaTone={
              weightedUpstreamErrorPct === null
                ? 'neutral'
                : weightedUpstreamErrorPct <= 2
                  ? 'positive'
                  : 'negative'
            }
            comparisonLabel="gateway + upstream"
            icon={AlertTriangle}
          />

          <MetricCard
            variant="accent-border"
            rowTheme="amber"
            label="Budget Utilization"
            value={budgetUtilPct !== null ? `${budgetUtilPct.toFixed(1)}%` : 'Unavailable'}
            numericValue={budgetUtilPct ?? undefined}
            decimals={1}
            suffix="%"
            subtext={
              budgetUtilPct !== null
                ? `$${totalSpentUsd.toFixed(2)} of $${totalBudgetUsd.toFixed(2)} daily cap`
                : 'Tenant budget data unavailable'
            }
            gaugePercent={budgetUtilPct}
            trendDirection={budgetUtilPct !== null && budgetUtilPct < 80 ? 'flat' : 'up'}
            delta={
              budgetUtilPct !== null
                ? `$${Math.max(0, totalBudgetUsd - totalSpentUsd).toFixed(2)} left`
                : '—'
            }
            deltaTone={
              budgetUtilPct === null
                ? 'neutral'
                : budgetUtilPct < 80
                  ? 'positive'
                  : 'negative'
            }
            comparisonLabel={`${security?.tenants.length ?? 0} active tenants`}
            icon={Wallet}
          />

          <MetricCard
            variant="accent-border"
            rowTheme="amber"
            label="Security Events"
            value={security ? security.total_blocked.toLocaleString() : 'Unavailable'}
            numericValue={security ? security.total_blocked : undefined}
            subtext={
              security
                ? `${security.pii_redactions_24h.toLocaleString()} PII redactions (24h)`
                : 'Guard-In telemetry unavailable'
            }
            gaugePercent={
              security
                ? Math.min(100, (security.total_blocked / Math.max(1, security.total_screened)) * 1000)
                : null
            }
            trendDirection="down"
            delta={asrReductionPct !== null ? `-${asrReductionPct.toFixed(1)}% ASR` : '—'}
            deltaTone={asrReductionPct !== null ? 'positive' : 'neutral'}
            comparisonLabel={
              security ? `${security.redteam_asr_after_pct.toFixed(1)}% post-guard ASR` : 'Guard-In'
            }
            icon={ShieldCheck}
          />
        </div>
      </section>

      <section aria-label="Request Activity and Routing Mix" className="grid gap-4 lg:grid-cols-3">
        <CostComparisonChart data={series} />
        <TierMixChart data={series} />
      </section>

      {activeTrace && (
        <section aria-label="Latest Route and Explain Trace" className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 className="text-sm font-semibold">Latest Route &amp; Explain Trace</h2>
              <p className="text-xs text-muted-foreground">
                Request <span className="font-mono">{activeTrace.request_id}</span> &middot; Live
                selection, cost savings, M3 analysis, and hard-filter rejections
              </p>
            </div>
            <Link to="/playground">
              <Button variant="outline" size="sm" className="gap-1">
                Open Chatbot
                <ArrowRight className="size-3.5" />
              </Button>
            </Link>
          </div>

          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <ShineBorder tone="primary">
              <Card className="h-full border-0 py-3 ring-0">
                <CardContent className="space-y-1">
                  <p className="text-xs text-muted-foreground">Selected Model</p>
                  <div className="flex items-center justify-between gap-2">
                    <span className="truncate font-mono text-base font-semibold">
                      {activeTrace.meta.model_id}
                    </span>
                    <TierBadge tier={activeTrace.meta.tier} />
                  </div>
                </CardContent>
              </Card>
            </ShineBorder>
            <Card className="py-3">
              <CardContent className="space-y-1">
                <p className="text-xs text-muted-foreground">Actual Cost</p>
                <p className="font-mono text-lg font-semibold tabular-nums">
                  ${activeTrace.meta.cost_usd.toFixed(6)}
                </p>
                <p className="text-xs text-muted-foreground tabular-nums">
                  Baseline: ${activeTrace.meta.baseline_cost_usd.toFixed(6)}
                </p>
              </CardContent>
            </Card>
            <Card className="py-3">
              <CardContent className="space-y-1">
                <p className="text-xs text-muted-foreground">Cost Savings</p>
                <p className="font-mono text-lg font-semibold text-primary tabular-nums">
                  ${activeTrace.meta.savings_usd.toFixed(6)}
                </p>
                <p className="text-xs text-muted-foreground tabular-nums">
                  {(
                    (activeTrace.meta.savings_usd /
                      Math.max(activeTrace.meta.baseline_cost_usd, 1e-9)) *
                    100
                  ).toFixed(1)}
                  % saved vs ext-large
                </p>
              </CardContent>
            </Card>
            <Card className="py-3">
              <CardContent className="space-y-1">
                <p className="text-xs text-muted-foreground">Latency &amp; Hops</p>
                <p className="font-mono text-lg font-semibold tabular-nums">
                  <NumberTicker value={activeTrace.meta.latency_ms} suffix=" ms" />
                </p>
                <p className="text-xs text-muted-foreground">
                  {activeTrace.meta.hops} hop(s)
                </p>
              </CardContent>
            </Card>
          </div>

          <DecisionTracePanel analysis={activeTrace.analysis} decision={activeTrace.decision} />
        </section>
      )}

      <section aria-label="Provider Health and Active Alerts" className="grid gap-4 lg:grid-cols-5">
        <Card className="lg:col-span-3">
          <CardHeader className="flex flex-row items-center justify-between gap-2">
            <div>
              <CardTitle className="flex items-center gap-2">
                <Cpu className="size-4 text-primary" />
                Provider Health
              </CardTitle>
              <CardDescription>
                Live circuit-breaker posture across configured upstream and local providers
              </CardDescription>
            </div>
            {isAdmin && (
              <Link to="/models">
                <Button variant="outline" size="sm" className="gap-1">
                  Models &amp; Heatmap
                  <ArrowRight className="size-3.5" />
                </Button>
              </Link>
            )}
          </CardHeader>
          <CardContent className="grid gap-3 sm:grid-cols-2">
            {providerSummary.map((prov) => {
              const breakerState =
                prov.openBreakers > 0
                  ? 'open'
                  : prov.halfOpenBreakers > 0
                    ? 'half_open'
                    : 'closed'
              return (
                <div
                  key={prov.provider}
                  className="flex items-center justify-between rounded-lg border bg-muted/20 p-3 transition-colors hover:border-primary/30 hover:bg-muted/35"
                >
                  <div className="space-y-1">
                    <div className="flex items-center gap-2">
                      <span className="font-mono text-sm font-semibold capitalize">
                        {prov.provider}
                      </span>
                      <BreakerBadge state={breakerState} />
                    </div>
                    <p className="text-xs text-muted-foreground tabular-nums">
                      {prov.enabled}/{prov.models} enabled &middot; avg p50 {prov.avgP50} ms
                    </p>
                  </div>
                  {prov.openBreakers > 0 ? (
                    <Badge variant="destructive" className="text-[10px]">
                      {prov.openBreakers} OPEN
                    </Badge>
                  ) : (
                    <Badge variant="secondary" className="text-[10px]">
                      Healthy
                    </Badge>
                  )}
                </div>
              )
            })}
          </CardContent>
        </Card>

        <div className="lg:col-span-2">
          <ShineBorder tone={hasCriticalAlert ? 'rose' : 'amber'}>
            <Card className="border-0 ring-0">
              <CardHeader className="flex flex-row items-center justify-between">
                <div>
                  <CardTitle>Active Alerts</CardTitle>
                  <CardDescription>Drift, breakers, and budget guards</CardDescription>
                </div>
                <Badge variant="outline">{stats.active_alerts.length} active</Badge>
              </CardHeader>
              <CardContent className="space-y-2.5">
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
                        'rounded-lg border p-2.5 text-xs',
                        alert.severity === 'critical' && 'border-rose-500/30 bg-rose-500/5',
                        alert.severity === 'warning' && 'border-amber-500/30 bg-amber-500/5',
                        alert.severity === 'info' && 'border-border bg-muted/30'
                      )}
                    >
                      <div className="flex items-start justify-between gap-2">
                        <div className="flex items-center gap-2 font-medium">
                          <Icon
                            className={cn(
                              'size-3.5 shrink-0',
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
                      <p className="mt-1 text-muted-foreground">{alert.detail}</p>
                    </div>
                  )
                })}
              </CardContent>
            </Card>
          </ShineBorder>
        </div>
      </section>

      <Card>
        <CardHeader className="flex flex-row items-center justify-between gap-2">
          <div>
            <CardTitle>Recent API Requests</CardTitle>
            <CardDescription>
              Latest gateway decisions with model selection, token counts, and cost vs baseline
            </CardDescription>
          </div>
          {isAdmin && (
            <Link to="/live">
              <Button variant="outline" size="sm" className="gap-1">
                Live Stream
                <ArrowRight className="size-3.5" />
              </Button>
            </Link>
          )}
        </CardHeader>
        <CardContent>
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Request ID</TableHead>
                <TableHead>Profile</TableHead>
                <TableHead>Model / Provider</TableHead>
                <TableHead className="text-right">Tokens (in/out)</TableHead>
                <TableHead className="text-right">Latency</TableHead>
                <TableHead className="text-right">Cost / Saved</TableHead>
                <TableHead>Status</TableHead>
                <TableHead className="text-right">Action</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {recent.length === 0 ? (
                <TableRow>
                  <TableCell colSpan={8} className="py-8 text-center text-xs text-muted-foreground">
                    No processed requests yet. Send a message in Chatbot to see live gateway logs.
                  </TableCell>
                </TableRow>
              ) : (
                recent.map((req) => (
                <TableRow key={req.id}>
                  <TableCell>
                    <Link
                      to={`/requests/${req.id}`}
                      className="font-mono font-medium text-primary hover:underline"
                    >
                      {req.id.slice(0, 14)}
                    </Link>
                    <p className="text-[11px] text-muted-foreground">
                      {req.task_class} &middot; d={req.difficulty.toFixed(2)}
                    </p>
                  </TableCell>
                  <TableCell>
                    <ProfileBadge profile={req.profile} />
                  </TableCell>
                  <TableCell>
                    <div className="flex items-center gap-1.5">
                      <span className="font-mono font-medium">
                        {req.final_model_id ?? 'blocked'}
                      </span>
                      <TierBadge tier={req.tier} />
                    </div>
                    <p className="font-mono text-[11px] text-muted-foreground">{req.provider}</p>
                  </TableCell>
                  <TableCell className="text-right font-mono tabular-nums">
                    {req.input_tokens} / {req.output_tokens}
                  </TableCell>
                  <TableCell className="text-right font-mono tabular-nums">
                    {req.latency_ms} ms
                  </TableCell>
                  <TableCell className="text-right font-mono tabular-nums">
                    <div>${req.cost_usd.toFixed(5)}</div>
                    <div className="text-[11px] text-emerald-600 dark:text-emerald-400">
                      -${req.savings_usd.toFixed(5)}
                    </div>
                  </TableCell>
                  <TableCell>
                    <StatusBadge status={req.status} />
                  </TableCell>
                  <TableCell className="text-right">
                    {isAdmin ? (
                      <Link to={`/requests/${req.id}`}>
                        <Button variant="ghost" size="xs">
                          Trace
                        </Button>
                      </Link>
                    ) : (
                      <span className="font-mono text-[11px] text-muted-foreground">
                        {req.latency_ms} ms
                      </span>
                    )}
                  </TableCell>
                </TableRow>
                ))
              )}
            </TableBody>
          </Table>
        </CardContent>
      </Card>
    </div>
  )
}
