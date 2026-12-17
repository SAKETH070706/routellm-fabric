import * as React from 'react'
import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { Activity, AlertTriangle, Cpu, Power, Zap } from 'lucide-react'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { CHART_TOOLTIP_STYLE, ChartContainer } from '@/components/ui/chart'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { CapabilityHeatmap } from '@/components/dashboard/CapabilityHeatmap'
import { BreakerBadge, TierBadge } from '@/components/dashboard/StatusBadges'
import {
  fetchModelsHealth,
  injectMockCondition,
  toggleModelEnabled,
} from '@/lib/api'
import type {
  BreakerTimelineEvent,
  CapabilityCell,
  DriftEvent,
  ModelHealthItem,
} from '@/types/routellm'
import { cn } from 'cn'

export default function ModelsHealth() {
  const [models, setModels] = React.useState<ModelHealthItem[]>([])
  const [heatmap, setHeatmap] = React.useState<CapabilityCell[]>([])
  const [drift, setDrift] = React.useState<DriftEvent[]>([])
  const [timeline, setTimeline] = React.useState<BreakerTimelineEvent[]>([])
  const [selectedModelId, setSelectedModelId] = React.useState<string | null>(null)

  React.useEffect(() => {
    fetchModelsHealth().then((res) => {
      setModels(res.models)
      setHeatmap(res.heatmap)
      setDrift(res.drift)
      setTimeline(res.breakerTimeline)
    })
  }, [])

  const handleToggle = async (model: ModelHealthItem) => {
    const updated = await toggleModelEnabled(model.id, !model.enabled)
    setModels(updated)
  }

  const handleChaos = async (
    modelId: string,
    mode: 'healthy' | 'outage' | 'slowdown' | 'drift'
  ) => {
    const updated = await injectMockCondition(modelId, mode)
    setModels(updated)
  }

  const latencyChartData = models.map((m) => ({
    id: m.id,
    p50: m.p50_latency_ms,
    p95: m.p95_latency_ms,
    quality: Number((m.avg_quality * 100).toFixed(1)),
  }))

  return (
    <div className="space-y-6">
      <section aria-label="Interactive Provider and Model Cards" className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        {models.map((m) => {
          const isSelected = selectedModelId === m.id
          return (
            <Card
              key={m.id}
              onClick={() => setSelectedModelId((prev) => (prev === m.id ? null : m.id))}
              className={cn(
                'cursor-pointer py-4 transition-all duration-150 hover:-translate-y-0.5 hover:border-primary/40 hover:shadow-sm',
                isSelected && 'ring-2 ring-primary/40',
                m.breaker_state === 'open' && 'border-rose-500/40 bg-rose-500/5',
                !m.enabled && 'opacity-70'
              )}
            >
              <CardContent className="space-y-3">
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0">
                    <div className="flex items-center gap-1.5">
                      <Cpu className="size-3.5 shrink-0 text-primary" />
                      <span className="truncate font-mono text-sm font-semibold">{m.id}</span>
                    </div>
                    <p className="mt-0.5 truncate text-[11px] text-muted-foreground">
                      {m.provider} &middot; {m.vendor_model}
                    </p>
                  </div>
                  <TierBadge tier={m.tier} />
                </div>

                <div className="flex flex-wrap items-center justify-between gap-2">
                  <BreakerBadge state={m.breaker_state} />
                  <span className="font-mono text-xs text-muted-foreground tabular-nums">
                    {m.calls_24h.toLocaleString()} calls
                  </span>
                </div>

                <div className="grid grid-cols-3 gap-2 rounded-lg border bg-muted/25 p-2 text-center text-[11px] tabular-nums">
                  <div>
                    <p className="text-muted-foreground">p50</p>
                    <p className="font-mono font-semibold">{m.p50_latency_ms}ms</p>
                  </div>
                  <div>
                    <p className="text-muted-foreground">Quality</p>
                    <p className="font-mono font-semibold">{(m.avg_quality * 100).toFixed(0)}%</p>
                  </div>
                  <div>
                    <p className="text-muted-foreground">Err</p>
                    <p
                      className={cn(
                        'font-mono font-semibold',
                        m.error_rate_pct > 5 && 'text-rose-600 dark:text-rose-400'
                      )}
                    >
                      {m.error_rate_pct.toFixed(1)}%
                    </p>
                  </div>
                </div>
              </CardContent>
            </Card>
          )
        })}
      </section>

      <Card>
        <CardHeader>
          <CardTitle>Model Registry &amp; Circuit Breakers</CardTitle>
          <CardDescription>
            Real-time health, provider tiering, rolling error rates, and chaos test controls
          </CardDescription>
        </CardHeader>
        <CardContent>
          <div className="rounded-lg border">
            <Table>
              <TableHeader className="bg-muted/40">
                <TableRow>
                  <TableHead>Model</TableHead>
                  <TableHead>Tier / Locality</TableHead>
                  <TableHead>Breaker</TableHead>
                  <TableHead className="text-right">Error %</TableHead>
                  <TableHead className="text-right">p50 / p95</TableHead>
                  <TableHead className="text-right">Quality</TableHead>
                  <TableHead className="text-right">$/1M (In/Out)</TableHead>
                  <TableHead className="text-right">Controls</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {models.map((m) => (
                  <TableRow
                    key={m.id}
                    className={cn(selectedModelId === m.id && 'bg-primary/5')}
                  >
                    <TableCell>
                      <div className="flex items-center gap-2">
                        <span className="font-mono font-semibold">{m.id}</span>
                        {!m.enabled && (
                          <Badge variant="outline" className="text-[10px] text-muted-foreground">
                            DISABLED
                          </Badge>
                        )}
                      </div>
                      <p className="text-[11px] text-muted-foreground">
                        {m.provider} &middot; {m.vendor_model}
                      </p>
                    </TableCell>
                    <TableCell>
                      <div className="flex items-center gap-1.5">
                        <TierBadge tier={m.tier} />
                        <Badge variant="secondary" className="text-[10px]">
                          {m.locality}
                        </Badge>
                      </div>
                    </TableCell>
                    <TableCell>
                      <BreakerBadge state={m.breaker_state} />
                    </TableCell>
                    <TableCell className="text-right font-mono tabular-nums">
                      {m.error_rate_pct.toFixed(1)}%
                    </TableCell>
                    <TableCell className="text-right font-mono tabular-nums">
                      {m.p50_latency_ms} / {m.p95_latency_ms} ms
                    </TableCell>
                    <TableCell className="text-right font-mono tabular-nums">
                      {(m.avg_quality * 100).toFixed(1)}%
                    </TableCell>
                    <TableCell className="text-right font-mono tabular-nums">
                      ${m.price_in_per_mtok.toFixed(2)} / ${m.price_out_per_mtok.toFixed(2)}
                    </TableCell>
                    <TableCell className="text-right">
                      <div className="flex items-center justify-end gap-1.5">
                        <Button
                          variant={m.enabled ? 'outline' : 'default'}
                          size="xs"
                          onClick={() => handleToggle(m)}
                          title={m.enabled ? 'Disable model' : 'Enable model'}
                        >
                          <Power className="mr-1 size-3" />
                          {m.enabled ? 'Disable' : 'Enable'}
                        </Button>
                        {m.provider === 'mock' || m.id === 'ext-medium-2' || m.id === 'ext-small-2' ? (
                          <Button
                            variant="secondary"
                            size="xs"
                            onClick={() =>
                              handleChaos(
                                m.id,
                                m.breaker_state === 'open' ? 'healthy' : 'outage'
                              )
                            }
                            title="Toggle simulated outage"
                          >
                            <Zap className="mr-1 size-3" />
                            {m.breaker_state === 'open' ? 'Recover' : 'Trip'}
                          </Button>
                        ) : null}
                      </div>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        </CardContent>
      </Card>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>Latency p50 &amp; p95 by Model</CardTitle>
            <CardDescription>End-to-end provider response latency in milliseconds</CardDescription>
          </CardHeader>
          <CardContent>
            <ChartContainer heightClassName="h-[260px]">
              <BarChart data={latencyChartData} margin={{ top: 8, right: 12, left: -12, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" className="stroke-border/60" />
                <XAxis dataKey="id" tick={{ fontSize: 10 }} />
                <YAxis tick={{ fontSize: 11 }} />
                <Tooltip contentStyle={CHART_TOOLTIP_STYLE} />
                <Legend wrapperStyle={{ fontSize: '12px' }} />
                <Bar dataKey="p50" name="p50 (ms)" fill="#0ea5e9" radius={[3, 3, 0, 0]} isAnimationActive={false} />
                <Bar dataKey="p95" name="p95 (ms)" fill="#6366f1" radius={[3, 3, 0, 0]} isAnimationActive={false} />
              </BarChart>
            </ChartContainer>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>Verified Quality by Model</CardTitle>
            <CardDescription>Rolling empirical quality score (%) across active traffic</CardDescription>
          </CardHeader>
          <CardContent>
            <ChartContainer heightClassName="h-[260px]">
              <BarChart data={latencyChartData} margin={{ top: 8, right: 12, left: -12, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" className="stroke-border/60" />
                <XAxis dataKey="id" tick={{ fontSize: 10 }} />
                <YAxis domain={[50, 100]} tick={{ fontSize: 11 }} />
                <Tooltip
                  contentStyle={CHART_TOOLTIP_STYLE}
                  formatter={(v) => [`${v}%`, 'Quality']}
                />
                <Bar dataKey="quality" name="Quality (%)" fill="#10b981" radius={[4, 4, 0, 0]} isAnimationActive={false} />
              </BarChart>
            </ChartContainer>
          </CardContent>
        </Card>
      </div>

      <CapabilityHeatmap cells={heatmap} />

      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2">
              <AlertTriangle className="size-4 text-amber-500" />
              EWMA Quality Drift Events
            </CardTitle>
            <CardDescription>
              Fires when slow EWMA - fast EWMA &gt; 0.15 for 10 consecutive updates
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-3">
            {drift.map((ev) => (
              <div key={ev.id} className="rounded-lg border p-3 text-xs">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span className="font-mono font-semibold">{ev.model_id}</span>
                    <Badge variant="secondary" className="font-mono text-[10px]">
                      {ev.task_class}
                    </Badge>
                  </div>
                  <Badge
                    variant="outline"
                    className={
                      ev.status === 'active'
                        ? 'border-rose-500/30 bg-rose-500/10 text-rose-700 dark:text-rose-300'
                        : 'border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300'
                    }
                  >
                    {ev.status.toUpperCase()}
                  </Badge>
                </div>
                <p className="mt-1.5 font-mono text-[11px] text-muted-foreground tabular-nums">
                  slow={ev.slow_ewma.toFixed(2)} &middot; fast={ev.fast_ewma.toFixed(2)} &middot;
                  delta={ev.delta.toFixed(2)}
                </p>
                <p className="mt-1 text-muted-foreground">{ev.action_taken}</p>
              </div>
            ))}
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2">
              <Activity className="size-4 text-primary" />
              Circuit-Breaker Timeline
            </CardTitle>
            <CardDescription>Recent Redis breaker state transitions</CardDescription>
          </CardHeader>
          <CardContent className="space-y-3">
            {timeline.map((item) => (
              <div key={item.id} className="flex items-start justify-between gap-3 rounded-lg border p-3 text-xs">
                <div>
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-mono font-semibold">{item.model_id}</span>
                    <BreakerBadge state={item.from_state} />
                    <span className="text-muted-foreground">&rarr;</span>
                    <BreakerBadge state={item.to_state} />
                  </div>
                  <p className="mt-1.5 text-muted-foreground">{item.reason}</p>
                </div>
                <span className="shrink-0 font-mono text-[11px] text-muted-foreground">
                  {item.timestamp}
                </span>
              </div>
            ))}
          </CardContent>
        </Card>
      </div>
    </div>
  )
}
