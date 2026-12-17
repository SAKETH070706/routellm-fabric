import * as React from 'react'
import {
  CartesianGrid,
  Cell,
  ResponsiveContainer,
  Scatter,
  ScatterChart,
  Tooltip,
  XAxis,
  YAxis,
  ZAxis,
} from 'recharts'
import { Download, Play, Trophy } from 'lucide-react'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { TierBadge } from '@/components/dashboard/StatusBadges'
import { fetchBenchmarks, runNewBenchmark } from '@/lib/api'
import type { BenchmarkReport } from '@/types/routellm'

export default function BenchmarkAudit() {
  const [reports, setReports] = React.useState<BenchmarkReport[]>([])
  const [running, setRunning] = React.useState(false)

  React.useEffect(() => {
    fetchBenchmarks().then(setReports)
  }, [])

  const activeReport = reports[0] ?? null

  const handleRunAudit = async () => {
    setRunning(true)
    try {
      const next = await runNewBenchmark()
      setReports((prev) => [next, ...prev])
    } finally {
      setRunning(false)
    }
  }

  const handleDownloadJson = () => {
    if (!activeReport) return
    const blob = new Blob([JSON.stringify(activeReport, null, 2)], {
      type: 'application/json',
    })
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = `${activeReport.id}.json`
    link.click()
    URL.revokeObjectURL(url)
  }

  if (!activeReport) {
    return (
      <Card className="p-8 text-center text-sm text-muted-foreground">
        Loading benchmark audit report...
      </Card>
    )
  }

  const scatterData = activeReport.systems.map((s) => ({
    name: s.system,
    cost: s.total_cost_usd,
    quality: Number((s.avg_quality * 100).toFixed(1)),
    p95: s.p95_latency_ms,
    is_ours: Boolean(s.is_ours),
  }))

  return (
    <div className="space-y-6">
      <div className="flex flex-col justify-between gap-3 sm:flex-row sm:items-center">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="text-base font-semibold">{activeReport.name}</h2>
            <Badge variant="secondary" className="font-mono text-[11px]">
              n={activeReport.dataset_size}
            </Badge>
            <Badge
              variant="outline"
              className="border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300"
            >
              Judge-Human Agreement: {activeReport.judge_human_agreement_pct.toFixed(1)}%
            </Badge>
          </div>
          <p className="mt-1 text-xs text-muted-foreground">
            Report ID: <span className="font-mono">{activeReport.id}</span> &middot; Generated{' '}
            {new Date(activeReport.created_at).toLocaleString()}
          </p>
        </div>

        <div className="flex items-center gap-2">
          <Button variant="outline" size="sm" onClick={handleDownloadJson} className="gap-1.5">
            <Download className="size-3.5" />
            Export JSON
          </Button>
          <Button size="sm" onClick={handleRunAudit} disabled={running} className="gap-1.5">
            <Play className="size-3.5" />
            {running ? 'Running Suite...' : 'Run Benchmark'}
          </Button>
        </div>
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Cost-vs-Quality Pareto Frontier</CardTitle>
          <CardDescription>
            Lower total cost (left) and higher quality (top) indicate Pareto dominance over static baselines
          </CardDescription>
        </CardHeader>
        <CardContent>
          <div className="h-[300px] w-full">
            <ResponsiveContainer width="100%" height="100%">
              <ScatterChart margin={{ top: 12, right: 20, bottom: 12, left: 0 }}>
                <CartesianGrid strokeDasharray="3 3" className="stroke-border/60" />
                <XAxis
                  type="number"
                  dataKey="cost"
                  name="Total Cost"
                  unit="$"
                  tick={{ fontSize: 11 }}
                  domain={[0, 'dataMax + 0.25']}
                />
                <YAxis
                  type="number"
                  dataKey="quality"
                  name="Quality"
                  unit="%"
                  tick={{ fontSize: 11 }}
                  domain={[72, 100]}
                />
                <ZAxis type="number" dataKey="p95" range={[110, 260]} name="p95 Latency (ms)" />
                <Tooltip
                  cursor={{ strokeDasharray: '3 3' }}
                  content={({ active, payload }) => {
                    if (!active || !payload?.length) return null
                    const pt = payload[0].payload as (typeof scatterData)[number]
                    return (
                      <div className="rounded-lg border bg-popover p-2.5 text-xs shadow-md">
                        <p className="font-semibold">{pt.name}</p>
                        <p className="mt-1 font-mono text-muted-foreground">
                          Cost: ${pt.cost.toFixed(2)} &middot; Quality: {pt.quality}%
                        </p>
                        <p className="font-mono text-muted-foreground">p95: {pt.p95} ms</p>
                      </div>
                    )
                  }}
                />
                <Scatter name="Systems" data={scatterData}>
                  {scatterData.map((entry) => (
                    <Cell
                      key={entry.name}
                      fill={entry.is_ours ? '#2563eb' : '#94a3b8'}
                      stroke={entry.is_ours ? '#1d4ed8' : '#64748b'}
                      strokeWidth={2}
                    />
                  ))}
                </Scatter>
              </ScatterChart>
            </ResponsiveContainer>
          </div>
          <div className="mt-2 flex flex-wrap items-center gap-4 text-xs text-muted-foreground">
            <span className="flex items-center gap-1.5">
              <span className="inline-block size-2.5 rounded-full bg-blue-600" />
              RouteLLM Fabric Profiles
            </span>
            <span className="flex items-center gap-1.5">
              <span className="inline-block size-2.5 rounded-full bg-slate-400" />
              Static Baselines
            </span>
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <Trophy className="size-4 text-amber-500" />
            Baseline Comparison Table
          </CardTitle>
          <CardDescription>
            Measured quality, cost, savings, latency, fallback rate, and ungrounded hallucination rate
          </CardDescription>
        </CardHeader>
        <CardContent>
          <div className="overflow-x-auto rounded-lg border">
            <table className="w-full text-xs">
              <thead>
                <tr className="border-b bg-muted/40 text-left text-muted-foreground">
                  <th className="px-3 py-2.5 font-medium">System</th>
                  <th className="px-3 py-2.5 font-medium text-right">Avg Quality</th>
                  <th className="px-3 py-2.5 font-medium text-right">Total Cost</th>
                  <th className="px-3 py-2.5 font-medium text-right">Savings</th>
                  <th className="px-3 py-2.5 font-medium text-right">p50 / p95</th>
                  <th className="px-3 py-2.5 font-medium text-right">Fallback %</th>
                  <th className="px-3 py-2.5 font-medium text-right">Hallucination %</th>
                </tr>
              </thead>
              <tbody>
                {activeReport.systems.map((row) => (
                  <tr
                    key={row.system}
                    className={
                      row.is_ours
                        ? 'border-b bg-primary/5 font-medium last:border-0'
                        : 'border-b last:border-0 hover:bg-muted/30'
                    }
                  >
                    <td className="px-3 py-2.5">
                      <div className="flex items-center gap-2">
                        <span>{row.system}</span>
                        {row.is_ours && (
                          <Badge className="h-4 px-1.5 text-[10px]">OURS</Badge>
                        )}
                      </div>
                    </td>
                    <td className="px-3 py-2.5 text-right font-mono tabular-nums">
                      {(row.avg_quality * 100).toFixed(1)}%
                    </td>
                    <td className="px-3 py-2.5 text-right font-mono tabular-nums">
                      ${row.total_cost_usd.toFixed(2)}
                    </td>
                    <td className="px-3 py-2.5 text-right font-mono text-emerald-600 dark:text-emerald-400 tabular-nums">
                      {row.cost_savings_pct.toFixed(1)}%
                    </td>
                    <td className="px-3 py-2.5 text-right font-mono tabular-nums">
                      {row.p50_latency_ms} / {row.p95_latency_ms} ms
                    </td>
                    <td className="px-3 py-2.5 text-right font-mono tabular-nums">
                      {row.fallback_rate_pct.toFixed(1)}%
                    </td>
                    <td className="px-3 py-2.5 text-right font-mono tabular-nums">
                      {row.hallucination_rate_pct.toFixed(1)}%
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Per-Category Breakdown</CardTitle>
          <CardDescription>
            Stratified performance across task classes vs Always-Large baseline
          </CardDescription>
        </CardHeader>
        <CardContent>
          <div className="overflow-x-auto rounded-lg border">
            <table className="w-full text-xs">
              <thead>
                <tr className="border-b bg-muted/40 text-left text-muted-foreground">
                  <th className="px-3 py-2.5 font-medium">Task Class</th>
                  <th className="px-3 py-2.5 font-medium text-right">Prompts</th>
                  <th className="px-3 py-2.5 font-medium">Dominant Tier</th>
                  <th className="px-3 py-2.5 font-medium text-right">RouteLLM Q</th>
                  <th className="px-3 py-2.5 font-medium text-right">Always-Large Q</th>
                  <th className="px-3 py-2.5 font-medium text-right">RouteLLM Cost</th>
                  <th className="px-3 py-2.5 font-medium text-right">Savings</th>
                </tr>
              </thead>
              <tbody>
                {activeReport.categories.map((cat) => (
                  <tr key={cat.category} className="border-b last:border-0 hover:bg-muted/30">
                    <td className="px-3 py-2.5 font-mono font-medium">{cat.category}</td>
                    <td className="px-3 py-2.5 text-right font-mono tabular-nums">{cat.count}</td>
                    <td className="px-3 py-2.5">
                      <TierBadge tier={cat.dominant_tier} />
                    </td>
                    <td className="px-3 py-2.5 text-right font-mono tabular-nums">
                      {(cat.routellm_quality * 100).toFixed(1)}%
                    </td>
                    <td className="px-3 py-2.5 text-right font-mono text-muted-foreground tabular-nums">
                      {(cat.always_large_quality * 100).toFixed(1)}%
                    </td>
                    <td className="px-3 py-2.5 text-right font-mono tabular-nums">
                      ${cat.routellm_cost_usd.toFixed(3)}
                    </td>
                    <td className="px-3 py-2.5 text-right font-mono font-semibold text-emerald-600 dark:text-emerald-400 tabular-nums">
                      {cat.savings_pct.toFixed(1)}%
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </CardContent>
      </Card>
    </div>
  )
}
