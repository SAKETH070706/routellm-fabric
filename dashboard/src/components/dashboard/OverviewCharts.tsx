import * as React from 'react'
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { CHART_TOOLTIP_STYLE, ChartContainer } from '@/components/ui/chart'
import type { TimeseriesPoint } from '@/types/routellm'

export function CostComparisonChart({ data }: { data: TimeseriesPoint[] }) {
  const [view, setView] = React.useState<'requests' | 'cost'>('requests')

  return (
    <Card className="col-span-1 lg:col-span-2">
      <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <CardTitle>
            {view === 'requests'
              ? 'Request Activity & Latency'
              : 'Cost Over Time (Actual vs Always-Large)'}
          </CardTitle>
          <CardDescription>
            {view === 'requests'
              ? 'Hourly gateway request volume and average latency across all tenants'
              : 'Hourly routed spend compared against routing 100% of traffic to ext-large'}
          </CardDescription>
        </div>
        <Tabs value={view} onValueChange={(v) => setView((v as 'requests' | 'cost') ?? 'requests')}>
          <TabsList>
            <TabsTrigger value="requests">Request Activity</TabsTrigger>
            <TabsTrigger value="cost">Cost vs Baseline</TabsTrigger>
          </TabsList>
        </Tabs>
      </CardHeader>
      <CardContent>
        <ChartContainer heightClassName="h-[280px]">
          {view === 'requests' ? (
            <AreaChart data={data} margin={{ top: 8, right: 12, left: -8, bottom: 0 }}>
              <defs>
                <linearGradient id="requestsFill" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="5%" stopColor="var(--chart-1)" stopOpacity={0.34} />
                  <stop offset="95%" stopColor="var(--chart-1)" stopOpacity={0.02} />
                </linearGradient>
                <linearGradient id="latencyFill" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="5%" stopColor="var(--chart-2)" stopOpacity={0.26} />
                  <stop offset="95%" stopColor="var(--chart-2)" stopOpacity={0.02} />
                </linearGradient>
              </defs>
              <CartesianGrid strokeDasharray="3 3" className="stroke-border/60" />
              <XAxis dataKey="time" tick={{ fontSize: 11 }} />
              <YAxis yAxisId="left" tick={{ fontSize: 11 }} />
              <YAxis
                yAxisId="right"
                orientation="right"
                tick={{ fontSize: 11 }}
                tickFormatter={(v) => `${v}ms`}
              />
              <Tooltip contentStyle={CHART_TOOLTIP_STYLE} />
              <Legend wrapperStyle={{ fontSize: '12px' }} />
              <Area
                yAxisId="left"
                type="monotone"
                dataKey="requests"
                name="Requests"
                stroke="var(--chart-1)"
                strokeWidth={2.2}
                fill="url(#requestsFill)"
                isAnimationActive={false}
              />
              <Area
                yAxisId="right"
                type="monotone"
                dataKey="avg_latency_ms"
                name="Avg Latency (ms)"
                stroke="var(--chart-2)"
                strokeWidth={2}
                fill="url(#latencyFill)"
                isAnimationActive={false}
              />
            </AreaChart>
          ) : (
            <AreaChart data={data} margin={{ top: 8, right: 12, left: -8, bottom: 0 }}>
              <defs>
                <linearGradient id="alwaysLargeFill" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="5%" stopColor="var(--chart-2)" stopOpacity={0.22} />
                  <stop offset="95%" stopColor="var(--chart-2)" stopOpacity={0.02} />
                </linearGradient>
                <linearGradient id="actualCostFill" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="5%" stopColor="var(--chart-1)" stopOpacity={0.36} />
                  <stop offset="95%" stopColor="var(--chart-1)" stopOpacity={0.04} />
                </linearGradient>
              </defs>
              <CartesianGrid strokeDasharray="3 3" className="stroke-border/60" />
              <XAxis dataKey="time" tick={{ fontSize: 11 }} />
              <YAxis tick={{ fontSize: 11 }} tickFormatter={(v) => `$${v}`} />
              <Tooltip
                contentStyle={CHART_TOOLTIP_STYLE}
                formatter={(value) => [`$${Number(value).toFixed(2)}`, '']}
              />
              <Legend wrapperStyle={{ fontSize: '12px' }} />
              <Area
                type="monotone"
                dataKey="always_large_cost"
                name="Always Large ($)"
                stroke="var(--chart-2)"
                strokeDasharray="4 4"
                strokeWidth={2}
                fill="url(#alwaysLargeFill)"
                isAnimationActive={false}
              />
              <Area
                type="monotone"
                dataKey="actual_cost"
                name="RouteLLM Actual ($)"
                stroke="var(--chart-1)"
                strokeWidth={2.2}
                fill="url(#actualCostFill)"
                isAnimationActive={false}
              />
            </AreaChart>
          )}
        </ChartContainer>
      </CardContent>
    </Card>
  )
}

export function TierMixChart({ data }: { data: TimeseriesPoint[] }) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>Routing Activity (Tier Mix)</CardTitle>
        <CardDescription>Request distribution across S, local, M, and L tiers</CardDescription>
      </CardHeader>
      <CardContent>
        <ChartContainer heightClassName="h-[280px]">
          <BarChart data={data} margin={{ top: 8, right: 8, left: -12, bottom: 0 }}>
            <CartesianGrid strokeDasharray="3 3" className="stroke-border/60" />
            <XAxis dataKey="time" tick={{ fontSize: 11 }} />
            <YAxis tick={{ fontSize: 11 }} />
            <Tooltip contentStyle={CHART_TOOLTIP_STYLE} />
            <Legend wrapperStyle={{ fontSize: '12px' }} />
            <Bar dataKey="tier_s" name="Tier S" stackId="a" fill="var(--chart-1)" isAnimationActive={false} />
            <Bar dataKey="tier_local" name="Local" stackId="a" fill="var(--chart-2)" isAnimationActive={false} />
            <Bar dataKey="tier_m" name="Tier M" stackId="a" fill="var(--chart-3)" isAnimationActive={false} />
            <Bar dataKey="tier_l" name="Tier L" stackId="a" fill="var(--chart-4)" radius={[3, 3, 0, 0]} isAnimationActive={false} />
          </BarChart>
        </ChartContainer>
      </CardContent>
    </Card>
  )
}
