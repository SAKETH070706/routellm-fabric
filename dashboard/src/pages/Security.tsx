import * as React from 'react'
import {
  Bar,
  BarChart,
  CartesianGrid,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { CheckCircle2, KeyRound, Lock, ShieldAlert, ShieldCheck } from 'lucide-react'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { CHART_TOOLTIP_STYLE, ChartContainer } from '@/components/ui/chart'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { MetricCard } from '@/components/dashboard/MetricCard'
import { ShimmerButton, ShineBorder } from '@/components/dashboard/MagicPrimitives'
import { fetchSecuritySummary, verifyLedgerChain } from '@/lib/api'
import type { LedgerVerificationResult, SecuritySummary } from '@/types/routellm'

export default function Security() {
  const [summary, setSummary] = React.useState<SecuritySummary | null>(null)
  const [ledger, setLedger] = React.useState<LedgerVerificationResult | null>(null)
  const [verifying, setVerifying] = React.useState(false)

  React.useEffect(() => {
    fetchSecuritySummary().then(setSummary)
  }, [])

  const handleVerifyLedger = async () => {
    setVerifying(true)
    try {
      const res = await verifyLedgerChain()
      setLedger(res)
    } finally {
      setVerifying(false)
    }
  }

  if (!summary) {
    return (
      <Card className="p-8 text-center text-sm text-muted-foreground">
        Loading security and governance telemetry...
      </Card>
    )
  }

  return (
    <div className="space-y-6">
      <section className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <MetricCard
          rowTheme="cyan"
          label="Requests Screened (24h)"
          value={summary.total_screened.toLocaleString()}
          numericValue={summary.total_screened}
          subtext="Guard-In + Normalization"
          gaugePercent={100}
          delta="100% screened"
          deltaTone="positive"
          comparisonLabel="all gateway traffic"
          icon={ShieldCheck}
        />
        <MetricCard
          rowTheme="amber"
          label="Blocked Requests"
          value={summary.total_blocked.toLocaleString()}
          numericValue={summary.total_blocked}
          delta={`${((summary.total_blocked / Math.max(1, summary.total_screened)) * 100).toFixed(2)}%`}
          deltaTone="neutral"
          subtext="Zero model spend incurred"
          gaugePercent={Math.min(100, (summary.total_blocked / Math.max(1, summary.total_screened)) * 1000)}
          comparisonLabel="pre-model block rate"
          icon={ShieldAlert}
        />
        <MetricCard
          rowTheme="amber"
          label="PII Redactions (24h)"
          value={summary.pii_redactions_24h.toLocaleString()}
          numericValue={summary.pii_redactions_24h}
          subtext="Redacted prior to external dispatch"
          gaugePercent={Math.min(100, (summary.pii_redactions_24h / Math.max(1, summary.total_screened)) * 100)}
          delta={`${((summary.pii_redactions_24h / Math.max(1, summary.total_screened)) * 100).toFixed(1)}%`}
          deltaTone="neutral"
          comparisonLabel="of screened traffic"
          icon={Lock}
        />
        <MetricCard
          rowTheme="violet"
          label="Red-Team Attack Success"
          value={`${summary.redteam_asr_after_pct.toFixed(1)}%`}
          numericValue={summary.redteam_asr_after_pct}
          decimals={1}
          suffix="%"
          delta={`down from ${summary.redteam_asr_before_pct.toFixed(0)}%`}
          deltaTone="positive"
          trendDirection="down"
          gaugePercent={summary.redteam_asr_after_pct}
          subtext="NFR-7 Guardrail Efficacy"
          comparisonLabel="post-guard ASR"
          icon={KeyRound}
        />
      </section>

      <div className="grid gap-4 lg:grid-cols-5">
        <Card className="lg:col-span-3">
          <CardHeader>
            <CardTitle>Guard-In Blocks by Reason</CardTitle>
            <CardDescription>
              Prompt injection, rate-limiter, privacy, and budget enforcement breakdown
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            <ChartContainer heightClassName="h-[230px]">
              <BarChart
                data={summary.blocks_by_reason}
                layout="vertical"
                margin={{ top: 4, right: 16, left: 10, bottom: 4 }}
              >
                <CartesianGrid strokeDasharray="3 3" className="stroke-border/60" />
                <XAxis type="number" tick={{ fontSize: 11 }} />
                <YAxis type="category" dataKey="code" width={145} tick={{ fontSize: 10 }} />
                <Tooltip contentStyle={CHART_TOOLTIP_STYLE} />
                <Bar dataKey="count" name="Blocked Count" fill="#ef4444" radius={[0, 4, 4, 0]} isAnimationActive={false} />
              </BarChart>
            </ChartContainer>
          </CardContent>
        </Card>

        <div className="lg:col-span-2">
          <ShineBorder tone={ledger?.verified ? 'emerald' : 'primary'} className="h-full">
            <Card className="h-full border-0 ring-0">
              <CardHeader>
                <CardTitle>SHA-256 Hash-Chain Ledger</CardTitle>
                <CardDescription>
                  Tamper-evident hash chain across all billing and routing audit events
                </CardDescription>
              </CardHeader>
              <CardContent className="space-y-4">
                <div className="rounded-lg border bg-muted/30 p-3 text-xs">
                  <p className="text-muted-foreground">Verification Status</p>
                  {ledger ? (
                    <div className="mt-2 space-y-1.5">
                      <div className="flex items-center gap-2 font-semibold text-emerald-600 dark:text-emerald-400">
                        <CheckCircle2 className="size-4" />
                        <span>
                          Chain Verified ({ledger.checked_entries.toLocaleString()} entries)
                        </span>
                      </div>
                      <p className="font-mono text-[11px] break-all text-muted-foreground">
                        Head: {ledger.head_hash}
                      </p>
                      <p className="text-[11px] text-muted-foreground">
                        Verified in {ledger.duration_ms} ms at{' '}
                        {new Date(ledger.verified_at).toLocaleTimeString()}
                      </p>
                    </div>
                  ) : (
                    <p className="mt-1 text-muted-foreground">
                      Run verification to recompute SHA-256 chain hashes from genesis entry.
                    </p>
                  )}
                </div>

                <ShimmerButton
                  onClick={handleVerifyLedger}
                  disabled={verifying}
                  className="w-full"
                >
                  <ShieldCheck className="size-4" />
                  {verifying ? 'Verifying SHA-256 Chain...' : 'Verify Ledger Integrity'}
                </ShimmerButton>
              </CardContent>
            </Card>
          </ShineBorder>
        </div>
      </div>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>Tenant Budget Monitoring</CardTitle>
            <CardDescription>
              Redis atomic micro-USD reservation vs daily spend caps
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            {summary.tenants.map((t) => {
              const pct = Math.min(100, (t.spent_today_usd / t.daily_budget_usd) * 100)
              return (
                <div key={t.tenant_id} className="space-y-2 rounded-lg border p-3 text-xs">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <span className="font-semibold">{t.name}</span>
                      <span className="ml-2 font-mono text-muted-foreground">({t.tenant_id})</span>
                    </div>
                    <Badge variant="outline" className="font-mono text-[10px]">
                      {t.privacy_policy}
                    </Badge>
                  </div>
                  <div className="h-2 w-full overflow-hidden rounded-full bg-muted">
                    <div
                      className={
                        pct >= 80
                          ? 'h-full bg-amber-500 transition-all'
                          : 'h-full bg-primary transition-all'
                      }
                      style={{ width: `${pct}%` }}
                    />
                  </div>
                  <div className="flex flex-wrap items-center justify-between text-[11px] text-muted-foreground tabular-nums">
                    <span>
                      ${t.spent_today_usd.toFixed(2)} / ${t.daily_budget_usd.toFixed(2)} daily (
                      {pct.toFixed(0)}%)
                    </span>
                    <span>
                      RPM: {t.current_rpm}/{t.rpm_limit} &middot; Req cap: $
                      {t.per_request_cap_usd.toFixed(2)}
                    </span>
                  </div>
                </div>
              )
            })}
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>Rate-Limit &amp; Audit Events</CardTitle>
            <CardDescription>429 throttles and 402 budget cap rejections</CardDescription>
          </CardHeader>
          <CardContent>
            <div className="rounded-lg border">
              <Table>
                <TableHeader className="bg-muted/40">
                  <TableRow>
                    <TableHead>Time</TableHead>
                    <TableHead>Tenant</TableHead>
                    <TableHead>Limit</TableHead>
                    <TableHead>Action</TableHead>
                    <TableHead>Request</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {summary.rate_limit_events.map((ev) => (
                    <TableRow key={ev.id}>
                      <TableCell className="font-mono text-muted-foreground">
                        {ev.timestamp}
                      </TableCell>
                      <TableCell className="font-mono">{ev.tenant_id}</TableCell>
                      <TableCell>
                        <Badge variant="secondary" className="font-mono text-[10px]">
                          {ev.limit_type}
                        </Badge>
                      </TableCell>
                      <TableCell className="font-mono text-rose-600 dark:text-rose-400">
                        {ev.action}
                      </TableCell>
                      <TableCell className="font-mono text-muted-foreground">
                        {ev.request_id}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </div>
          </CardContent>
        </Card>
      </div>
    </div>
  )
}
