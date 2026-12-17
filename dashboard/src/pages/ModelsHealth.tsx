import * as React from 'react'
import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { Activity, AlertTriangle, Power, Zap } from 'lucide-react'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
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

export default function ModelsHealth() {
  const [models, setModels] = React.useState<ModelHealthItem[]>([])
  const [heatmap, setHeatmap] = React.useState<CapabilityCell[]>([])
  const [drift, setDrift] = React.useState<DriftEvent[]>([])
  const [timeline, setTimeline] = React.useState<BreakerTimelineEvent[]>([])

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
      <Card>
        <CardHeader>
          <CardTitle>Model Registry &amp; Circuit Breakers</CardTitle>
          <CardDescription>
            Real-time health, provider tiering, rolling error rates, and chaos test controls
          </CardDescription>
        </CardHeader>
        <CardContent>
          <div className="overflow-x-auto rounded-lg border">
            <table className="w-full text-xs">
              <thead>
                <tr className="border-b bg-muted/40 text-left text-muted-foreground">
                  <th className="px-3 py-2.5 font-medium">Model</th>
                  <th className="px-3 py-2.5 font-medium">Tier / Locality</th>
                  <th className="px-3 py-2.5 font-medium">Breaker</th>
                  <th className="px-3 py-2.5 font-medium text-right">Error %</th>
                  <th className="px-3 py-2.5 font-medium text-right">p50 / p95</th>
                  <th className="px-3 py-2.5 font-medium text-right">Quality</th>
                  <th className="px-3 py-2.5 font-medium text-right">$/1M (In/Out)</th>
                  <th className="px-3 py-2.5 font-medium text-right">Controls</th>
                </tr>
              </thead>
              <tbody>
                {models.map((m) => (
                  <tr key={m.id} className="border-b last:border-0 hover:bg-muted/30">
                    <td className="px-3 py-2.5">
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
                    </td>
                    <td className="px-3 py-2.5">
                      <div className="flex items-center gap-1.5">
                        <TierBadge tier={m.tier} />
                        <Badge variant="secondary" className="text-[10px]">
                          {m.locality}
                        </Badge>
                      </div>
                    </td>
                    <td className="px-3 py-2.5">
                      <BreakerBadge state={m.breaker_state} />
                    </td>
                    <td className="px-3 py-2.5 text-right font-mono tabular-nums">
                      {m.error_rate_pct.toFixed(1)}%
                    </td>
                    <td className="px-3 py-2.5 text-right font-mono tabular-nums">
                      {m.p50_latency_ms} / {m.p95_latency_ms} ms
                    </td>
                    <td className="px-3 py-2.5 text-right font-mono tabular-nums">
                      {(m.avg_quality * 100).toFixed(1)}%
                    </td>
                    <td className="px-3 py-2.5 text-right font-mono tabular-nums">
                      ${m.price_in_per_mtok.toFixed(2)} / ${m.price_out_per_mtok.toFixed(2)}
                    </td>
                    <td className="px-3 py-2.5 text-right">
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
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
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
            <div className="h-[260px] w-full">
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={latencyChartData} margin={{ top: 8, right: 12, left: -12, bottom: 0 }}>
                  <CartesianGrid strokeDasharray="3 3" className="stroke-border/60" />
                  <XAxis dataKey="id" tick={{ fontSize: 10 }} />
                  <YAxis tick={{ fontSize: 11 }} />
                  <Tooltip
                    contentStyle={{
                      backgroundColor: 'var(--popover)',
                      borderColor: 'var(--border)',
                      borderRadius: '0.5rem',
                      fontSize: '12px',
                    }}
                  />
                  <Legend wrapperStyle={{ fontSize: '12px' }} />
                  <Bar dataKey="p50" name="p50 (ms)" fill="#0ea5e9" radius={[3, 3, 0, 0]} />
                  <Bar dataKey="p95" name="p95 (ms)" fill="#6366f1" radius={[3, 3, 0, 0]} />
                </BarChart>
              </ResponsiveContainer>
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>Verified Quality by Model</CardTitle>
            <CardDescription>Rolling empirical quality score (%) across active traffic</CardDescription>
          </CardHeader>
          <CardContent>
            <div className="h-[260px] w-full">
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={latencyChartData} margin={{ top: 8, right: 12, left: -12, bottom: 0 }}>
                  <CartesianGrid strokeDasharray="3 3" className="stroke-border/60" />
                  <XAxis dataKey="id" tick={{ fontSize: 10 }} />
                  <YAxis domain={[50, 100]} tick={{ fontSize: 11 }} />
                  <Tooltip
                    contentStyle={{
                      backgroundColor: 'var(--popover)',
                      borderColor: 'var(--border)',
                      borderRadius: '0.5rem',
                      fontSize: '12px',
                    }}
                    formatter={(v) => [`${v}%`, 'Quality']}
                  />
                  <Bar dataKey="quality" name="Quality (%)" fill="#10b981" radius={[4, 4, 0, 0]} />
                </BarChart>
              </ResponsiveContainer>
            </div>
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
