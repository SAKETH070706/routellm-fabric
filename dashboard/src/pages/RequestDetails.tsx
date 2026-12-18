import * as React from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { ArrowLeft, Flag, Layers, Sparkles } from 'lucide-react'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { DecisionTracePanel } from '@/components/dashboard/DecisionTracePanel'
import { NumberTicker } from '@/components/dashboard/NumberTicker'
import { ProfileBadge, StatusBadge, TierBadge } from '@/components/dashboard/StatusBadges'
import { fetchRequestDetail, fetchRequests } from '@/lib/api'
import type { RequestDetail, RequestRecordItem } from '@/types/routellm'

export default function RequestDetails() {
  const { id } = useParams<{ id: string }>()
  const navigate = useNavigate()
  const [detail, setDetail] = React.useState<RequestDetail | null>(null)
  const [list, setList] = React.useState<RequestRecordItem[]>([])

  React.useEffect(() => {
    fetchRequests().then(setList)
  }, [])

  React.useEffect(() => {
    const targetId = id ?? 'req_9f2a8c41b01e'
    fetchRequestDetail(targetId).then(setDetail)
  }, [id])

  if (!detail) {
    return (
      <Card className="p-8 text-center text-sm text-muted-foreground">
        Loading request trace...
      </Card>
    )
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-col justify-between gap-3 sm:flex-row sm:items-center">
        <div className="flex items-center gap-3">
          <Link to="/live">
            <Button variant="outline" size="sm" className="gap-1.5">
              <ArrowLeft className="size-3.5" />
              Back to Live
            </Button>
          </Link>
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="font-mono text-base font-semibold">{detail.id}</h2>
              <StatusBadge status={detail.status} />
              <ProfileBadge profile={detail.profile} />
              <TierBadge tier={detail.tier} />
            </div>
            <p className="text-xs text-muted-foreground">
              Tenant <span className="font-mono">{detail.tenant_id}</span> &middot;{' '}
              {new Date(detail.created_at).toLocaleString()}
            </p>
          </div>
        </div>

        <div className="w-full sm:w-64">
          <Select
            value={detail.id}
            onValueChange={(nextId) => {
              if (nextId) navigate(`/requests/${nextId}`)
            }}
          >
            <SelectTrigger className="w-full">
              <SelectValue placeholder="Jump to request" />
            </SelectTrigger>
            <SelectContent>
              {list.map((item) => (
                <SelectItem key={item.id} value={item.id}>
                  {item.id.slice(0, 14)} ({item.task_class})
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      </div>

      <section
        aria-label="Request Trace Summary"
        className="grid auto-rows-fr grid-cols-1 gap-3.5 sm:grid-cols-2 lg:grid-cols-4"
      >
        <Card className="h-full rounded-xl border-2 border-cyan-500/35 bg-card py-3 ring-0 shadow-sm transition-all duration-200 ease-out hover:-translate-y-0.5 hover:border-cyan-500/65 hover:shadow-md dark:border-cyan-400/35 dark:bg-[#0b0d12] dark:shadow-[0_6px_18px_-8px_rgba(0,0,0,0.75),0_0_16px_-8px_rgba(34,211,238,0.22)] dark:hover:border-cyan-400/65 dark:hover:shadow-[0_10px_24px_-8px_rgba(0,0,0,0.85),0_0_22px_-6px_rgba(34,211,238,0.36)]">
          <CardContent className="space-y-1">
            <p className="text-[11px] font-medium text-muted-foreground">Chosen Model</p>
            <p className="font-mono text-base font-semibold sm:text-lg">
              {detail.final_model_id ?? detail.error_code ?? 'None'}
            </p>
            <p className="text-[11px] text-muted-foreground">
              {detail.provider} &middot; {detail.hops} hop(s) &middot;{' '}
              {detail.cache_hit ? 'Cache hit' : 'Direct call'}
            </p>
          </CardContent>
        </Card>

        <Card className="h-full rounded-xl border-2 border-cyan-500/35 bg-card py-3 ring-0 shadow-sm transition-all duration-200 ease-out hover:-translate-y-0.5 hover:border-cyan-500/65 hover:shadow-md dark:border-cyan-400/35 dark:bg-[#0b0d12] dark:shadow-[0_6px_18px_-8px_rgba(0,0,0,0.75),0_0_16px_-8px_rgba(34,211,238,0.22)] dark:hover:border-cyan-400/65 dark:hover:shadow-[0_10px_24px_-8px_rgba(0,0,0,0.85),0_0_22px_-6px_rgba(34,211,238,0.36)]">
          <CardContent className="space-y-1">
            <p className="text-[11px] font-medium text-muted-foreground">Cost vs Baseline</p>
            <p className="font-mono text-base font-semibold tabular-nums sm:text-lg">
              ${detail.cost_usd.toFixed(6)}
            </p>
            <p className="text-[11px] text-emerald-600 dark:text-emerald-400 tabular-nums">
              Saved ${detail.savings_usd.toFixed(5)} vs ${detail.baseline_cost_usd.toFixed(4)}
            </p>
          </CardContent>
        </Card>

        <Card className="h-full rounded-xl border-2 border-cyan-500/35 bg-card py-3 ring-0 shadow-sm transition-all duration-200 ease-out hover:-translate-y-0.5 hover:border-cyan-500/65 hover:shadow-md dark:border-cyan-400/35 dark:bg-[#0b0d12] dark:shadow-[0_6px_18px_-8px_rgba(0,0,0,0.75),0_0_16px_-8px_rgba(34,211,238,0.22)] dark:hover:border-cyan-400/65 dark:hover:shadow-[0_10px_24px_-8px_rgba(0,0,0,0.85),0_0_22px_-6px_rgba(34,211,238,0.36)]">
          <CardContent className="space-y-1">
            <p className="text-[11px] font-medium text-muted-foreground">End-to-End Latency</p>
            <p className="font-mono text-base font-semibold tabular-nums sm:text-lg">
              <NumberTicker value={detail.latency_ms} suffix=" ms" />
            </p>
            <p className="text-[11px] text-muted-foreground tabular-nums">
              Tokens: {detail.input_tokens} in / {detail.output_tokens} out &middot; Router{' '}
              {detail.router_overhead_ms} ms
            </p>
          </CardContent>
        </Card>

        <Card className="h-full rounded-xl border-2 border-cyan-500/35 bg-card py-3 ring-0 shadow-sm transition-all duration-200 ease-out hover:-translate-y-0.5 hover:border-cyan-500/65 hover:shadow-md dark:border-cyan-400/35 dark:bg-[#0b0d12] dark:shadow-[0_6px_18px_-8px_rgba(0,0,0,0.75),0_0_16px_-8px_rgba(34,211,238,0.22)] dark:hover:border-cyan-400/65 dark:hover:shadow-[0_10px_24px_-8px_rgba(0,0,0,0.85),0_0_22px_-6px_rgba(34,211,238,0.36)]">
          <CardContent className="space-y-1">
            <p className="text-[11px] font-medium text-muted-foreground">Flags &amp; Tools</p>
            <div className="flex flex-wrap gap-1 pt-0.5">
              {detail.flags.length === 0 && detail.tools_used.length === 0 ? (
                <Badge variant="outline" className="text-[10px]">
                  CLEAN
                </Badge>
              ) : (
                <>
                  {detail.flags.map((f) => (
                    <Badge key={f} variant="secondary" className="gap-1 font-mono text-[10px]">
                      <Flag className="size-2.5" />
                      {f}
                    </Badge>
                  ))}
                  {detail.tools_used.map((t) => (
                    <Badge key={t} variant="outline" className="gap-1 font-mono text-[10px]">
                      <Layers className="size-2.5" />
                      {t}
                    </Badge>
                  ))}
                </>
              )}
            </div>
          </CardContent>
        </Card>
      </section>

      <section className="grid gap-4 md:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-sm">
              <Sparkles className="size-4 text-primary" />
              Redacted Prompt Preview
            </CardTitle>
            <CardDescription>Escaped plain text (PII redacted before external dispatch)</CardDescription>
          </CardHeader>
          <CardContent>
            <pre className="whitespace-pre-wrap rounded-lg border bg-muted/40 p-3 font-mono text-xs leading-relaxed">
              {detail.prompt_preview}
            </pre>
          </CardContent>
        </Card>
        <Card>
          <CardHeader>
            <CardTitle className="text-sm">Model Response Output</CardTitle>
            <CardDescription>Rendered strictly as escaped text (T14 XSS-safe)</CardDescription>
          </CardHeader>
          <CardContent>
            <pre className="whitespace-pre-wrap rounded-lg border bg-muted/40 p-3 font-mono text-xs leading-relaxed">
              {detail.response_preview}
            </pre>
          </CardContent>
        </Card>
      </section>

      <DecisionTracePanel
        analysis={detail.analysis}
        decision={detail.decision}
        calls={detail.calls}
        evaluations={detail.evaluations}
      />
    </div>
  )
}
