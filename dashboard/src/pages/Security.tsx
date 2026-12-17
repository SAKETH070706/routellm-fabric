import * as React from 'react'
import {
  Bar,
  BarChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { CheckCircle2, KeyRound, Lock, ShieldAlert, ShieldCheck } from 'lucide-react'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { MetricCard } from '@/components/dashboard/MetricCard'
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
          label="Requests Screened (24h)"
          value={summary.total_screened.toLocaleString()}
          subtext="Guard-In + Normalization"
          icon={ShieldCheck}
        />
        <MetricCard
          label="Blocked Requests"
          value={summary.total_blocked.toLocaleString()}
          delta={`${((summary.total_blocked / summary.total_screened) * 100).toFixed(2)}%`}
          deltaTone="neutral"
          subtext="Zero model spend incurred"
          icon={ShieldAlert}
          accentClass="bg-rose-500/12 text-rose-600 dark:text-rose-400"
        />
        <MetricCard
          label="PII Redactions (24h)"
          value={summary.pii_redactions_24h.toLocaleString()}
          subtext="Redacted prior to external dispatch"
          icon={Lock}
          accentClass="bg-amber-500/12 text-amber-600 dark:text-amber-400"
        />
        <MetricCard
          label="Red-Team Attack Success"
          value={`${summary.redteam_asr_after_pct.toFixed(1)}%`}
          delta={`down from ${summary.redteam_asr_before_pct.toFixed(0)}%`}
          deltaTone="positive"
          subtext="NFR-7 Guardrail Efficacy"
          icon={KeyRound}
          accentClass="bg-emerald-500/12 text-emerald-600 dark:text-emerald-400"
        />
      </section>

      <div className="grid gap-4 lg:grid-cols-5">
        <Card className="lg:col-span-3">
          <CardHeader>
            <CardTitle>Blocks by Reason</CardTitle>
            <CardDescription>
              Guard-In, rate-limiter, privacy, and budget enforcement breakdown
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="h-[220px] w-full">
              <ResponsiveContainer width="100%" height="100%">
                <BarChart
                  data={summary.blocks_by_reason}
                  layout="vertical"
                  margin={{ top: 4, right: 16, left: 10, bottom: 4 }}
                >
                  <CartesianGrid strokeDasharray="3 3" className="stroke-border/60" />
                  <XAxis type="number" tick={{ fontSize: 11 }} />
                  <YAxis type="category" dataKey="code" width={145} tick={{ fontSize: 10 }} />
                  <Tooltip
                    contentStyle={{
                      backgroundColor: 'var(--popover)',
                      borderColor: 'var(--border)',
                      borderRadius: '0.5rem',
                      fontSize: '12px',
                    }}
                  />
                  <Bar dataKey="count" name="Blocked Count" fill="#ef4444" radius={[0, 4, 4, 0]} />
                </BarChart>
              </ResponsiveContainer>
            </div>
          </CardContent>
        </Card>

        <Card className="lg:col-span-2">
          <CardHeader>
            <CardTitle>SHA-256 Audit Ledger</CardTitle>
            <CardDescription>
              Tamper-evident hash chain across all billing and routing events
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="rounded-lg border bg-muted/30 p-3 text-xs">
              <p className="text-muted-foreground">Verification Status</p>
              {ledger ? (
                <div className="mt-2 space-y-1.5">
                  <div className="flex items-center gap-2 font-semibold text-emerald-600 dark:text-emerald-400">
                    <CheckCircle2 className="size-4" />
                    <span>Chain Verified ({ledger.checked_entries.toLocaleString()} entries)</span>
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

            <Button onClick={handleVerifyLedger} disabled={verifying} className="w-full gap-2">
              <ShieldCheck className="size-4" />
              {verifying ? 'Verifying SHA-256 Chain...' : 'Verify Ledger Integrity'}
            </Button>
          </CardContent>
        </Card>
      </div>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>Tenant Budget Burn &amp; Privacy Policies</CardTitle>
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
                      ${t.spent_today_usd.toFixed(2)} / ${t.daily_budget_usd.toFixed(2)} daily ({pct.toFixed(0)}%)
                    </span>
                    <span>
                      RPM: {t.current_rpm}/{t.rpm_limit} &middot; Req cap: ${t.per_request_cap_usd.toFixed(2)}
                    </span>
                  </div>
                </div>
              )
            })}
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>Recent Rate-Limit &amp; Budget Events</CardTitle>
            <CardDescription>429 throttles and 402 budget cap rejections</CardDescription>
          </CardHeader>
          <CardContent>
            <div className="overflow-x-auto rounded-lg border">
              <table className="w-full text-xs">
                <thead>
                  <tr className="border-b bg-muted/40 text-left text-muted-foreground">
                    <th className="px-3 py-2 font-medium">Time</th>
                    <th className="px-3 py-2 font-medium">Tenant</th>
                    <th className="px-3 py-2 font-medium">Limit</th>
                    <th className="px-3 py-2 font-medium">Action</th>
                    <th className="px-3 py-2 font-medium">Request</th>
                  </tr>
                </thead>
                <tbody>
                  {summary.rate_limit_events.map((ev) => (
                    <tr key={ev.id} className="border-b last:border-0">
                      <td className="px-3 py-2 font-mono text-muted-foreground">{ev.timestamp}</td>
                      <td className="px-3 py-2 font-mono">{ev.tenant_id}</td>
                      <td className="px-3 py-2">
                        <Badge variant="secondary" className="font-mono text-[10px]">
                          {ev.limit_type}
                        </Badge>
                      </td>
                      <td className="px-3 py-2 font-mono text-rose-600 dark:text-rose-400">
                        {ev.action}
                      </td>
                      <td className="px-3 py-2 font-mono text-muted-foreground">{ev.request_id}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </CardContent>
        </Card>
      </div>
    </div>
  )
}
