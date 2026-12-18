import * as React from 'react'
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Legend,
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
import { CHART_TOOLTIP_STYLE, ChartContainer } from '@/components/ui/chart'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { ShimmerButton } from '@/components/dashboard/MagicPrimitives'
import { TierBadge } from '@/components/dashboard/StatusBadges'
import { fetchBenchmarks, runNewBenchmark } from '@/lib/api'
import type { BenchmarkReport } from '@/types/routellm'

export default function BenchmarkAudit() {
  const [reports, setReports] = React.useState<BenchmarkReport[]>([])
  const [selectedId, setSelectedId] = React.useState<string>('')
  const [running, setRunning] = React.useState(false)
  const [loaded, setLoaded] = React.useState(false)

  React.useEffect(() => {
    fetchBenchmarks().then((res) => {
      setReports(res)
      if (res[0]) setSelectedId(res[0].id)
      setLoaded(true)
    })
  }, [])

  const activeReport =
    reports.find((r) => r.id === selectedId) ?? reports[0] ?? null

  const handleRunAudit = async () => {
    setRunning(true)
    try {
      const next = await runNewBenchmark()
      if (next) {
        setReports((prev) => [next, ...prev])
        setSelectedId(next.id)
      }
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
        {loaded
          ? 'No benchmark runs recorded yet.'
          : 'Loading benchmark audit report...'}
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

  const latencyComparison = activeReport.systems.map((s) => ({
    system: s.system.replace('RouteLLM Fabric ', 'RouteLLM '),
    p50: s.p50_latency_ms,
    p95: s.p95_latency_ms,
  }))

  return (
    <div className="space-y-6">
      <div className="flex flex-col justify-between gap-3 lg:flex-row lg:items-center">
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
            Audit Record <span className="font-mono">{activeReport.id}</span> &middot; Generated{' '}
            {new Date(activeReport.created_at).toLocaleString()}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {reports.length > 1 && (
            <Select
              value={activeReport.id}
              onValueChange={(v) => v && setSelectedId(v)}
            >
              <SelectTrigger size="sm" className="w-56">
                <SelectValue placeholder="Select audit report" />
              </SelectTrigger>
              <SelectContent>
                {reports.map((rep) => (
                  <SelectItem key={rep.id} value={rep.id}>
                    {rep.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          )}
          <Button variant="outline" size="sm" onClick={handleDownloadJson} className="gap-1.5">
            <Download className="size-3.5" />
            Export JSON
          </Button>
          <ShimmerButton size="sm" onClick={handleRunAudit} disabled={running}>
            <Play className="size-3.5" />
            {running ? 'Running Suite...' : 'Run Benchmark'}
          </ShimmerButton>
        </div>
      </div>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>Cost-vs-Quality Pareto Frontier</CardTitle>
            <CardDescription>
              Lower total cost (left) and higher quality (top) show Pareto dominance over baselines
            </CardDescription>
          </CardHeader>
          <CardContent>
            <ChartContainer heightClassName="h-[290px]">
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
                <Scatter name="Systems" data={scatterData} isAnimationActive={false}>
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
            </ChartContainer>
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
            <CardTitle>Latency Comparison (p50 vs p95)</CardTitle>
            <CardDescription>
              Median and tail response times across routing systems
            </CardDescription>
          </CardHeader>
          <CardContent>
            <ChartContainer heightClassName="h-[290px]">
              <BarChart
                data={latencyComparison}
                layout="vertical"
                margin={{ top: 8, right: 16, left: 10, bottom: 0 }}
              >
                <CartesianGrid strokeDasharray="3 3" className="stroke-border/60" />
                <XAxis type="number" tick={{ fontSize: 11 }} unit="ms" />
                <YAxis type="category" dataKey="system" width={145} tick={{ fontSize: 10 }} />
                <Tooltip contentStyle={CHART_TOOLTIP_STYLE} />
                <Legend wrapperStyle={{ fontSize: '12px' }} />
                <Bar dataKey="p50" name="p50 (ms)" fill="#0ea5e9" radius={[0, 3, 3, 0]} isAnimationActive={false} />
                <Bar dataKey="p95" name="p95 (ms)" fill="#6366f1" radius={[0, 3, 3, 0]} isAnimationActive={false} />
              </BarChart>
            </ChartContainer>
          </CardContent>
        </Card>
      </div>

      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <Trophy className="size-4 text-amber-500" />
            Baseline Comparison &amp; Benchmark Results
          </CardTitle>
          <CardDescription>
            Measured quality, cost, savings, latency, fallback rate, and ungrounded hallucination rate
          </CardDescription>
        </CardHeader>
        <CardContent>
          <div className="rounded-lg border">
            <Table>
              <TableHeader className="bg-muted/40">
                <TableRow>
                  <TableHead>System</TableHead>
                  <TableHead className="text-right">Avg Quality</TableHead>
                  <TableHead className="text-right">Total Cost</TableHead>
                  <TableHead className="text-right">Savings</TableHead>
                  <TableHead className="text-right">p50 / p95</TableHead>
                  <TableHead className="text-right">Fallback %</TableHead>
                  <TableHead className="text-right">Hallucination %</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {activeReport.systems.map((row) => (
                  <TableRow
                    key={row.system}
                    className={row.is_ours ? 'bg-primary/5 font-medium' : undefined}
                  >
                    <TableCell>
                      <div className="flex items-center gap-2">
                        <span>{row.system}</span>
                        {row.is_ours && (
                          <Badge className="h-4 px-1.5 text-[10px]">OURS</Badge>
                        )}
                      </div>
                    </TableCell>
                    <TableCell className="text-right font-mono tabular-nums">
                      {(row.avg_quality * 100).toFixed(1)}%
                    </TableCell>
                    <TableCell className="text-right font-mono tabular-nums">
                      ${row.total_cost_usd.toFixed(2)}
                    </TableCell>
                    <TableCell className="text-right font-mono text-emerald-600 dark:text-emerald-400 tabular-nums">
                      {row.cost_savings_pct.toFixed(1)}%
                    </TableCell>
                    <TableCell className="text-right font-mono tabular-nums">
                      {row.p50_latency_ms} / {row.p95_latency_ms} ms
                    </TableCell>
                    <TableCell className="text-right font-mono tabular-nums">
                      {row.fallback_rate_pct.toFixed(1)}%
                    </TableCell>
                    <TableCell className="text-right font-mono tabular-nums">
                      {row.hallucination_rate_pct.toFixed(1)}%
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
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
          <div className="rounded-lg border">
            <Table>
              <TableHeader className="bg-muted/40">
                <TableRow>
                  <TableHead>Task Class</TableHead>
                  <TableHead className="text-right">Prompts</TableHead>
                  <TableHead>Dominant Tier</TableHead>
                  <TableHead className="text-right">RouteLLM Q</TableHead>
                  <TableHead className="text-right">Always-Large Q</TableHead>
                  <TableHead className="text-right">RouteLLM Cost</TableHead>
                  <TableHead className="text-right">Savings</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {activeReport.categories.map((cat) => (
                  <TableRow key={cat.category}>
                    <TableCell className="font-mono font-medium">{cat.category}</TableCell>
                    <TableCell className="text-right font-mono tabular-nums">{cat.count}</TableCell>
                    <TableCell>
                      <TierBadge tier={cat.dominant_tier} />
                    </TableCell>
                    <TableCell className="text-right font-mono tabular-nums">
                      {(cat.routellm_quality * 100).toFixed(1)}%
                    </TableCell>
                    <TableCell className="text-right font-mono text-muted-foreground tabular-nums">
                      {(cat.always_large_quality * 100).toFixed(1)}%
                    </TableCell>
                    <TableCell className="text-right font-mono tabular-nums">
                      ${cat.routellm_cost_usd.toFixed(3)}
                    </TableCell>
                    <TableCell className="text-right font-mono font-semibold text-emerald-600 dark:text-emerald-400 tabular-nums">
                      {cat.savings_pct.toFixed(1)}%
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        </CardContent>
      </Card>
    </div>
  )
}
