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

      <section className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Card className="py-3">
          <CardContent className="space-y-1">
            <p className="text-xs text-muted-foreground">Chosen Model</p>
            <p className="font-mono text-lg font-semibold">
              {detail.final_model_id ?? detail.error_code ?? 'None'}
            </p>
            <p className="text-xs text-muted-foreground">
              {detail.hops} hop(s) &middot; {detail.cache_hit ? 'Semantic cache hit' : 'Direct call'}
            </p>
          </CardContent>
        </Card>
        <Card className="py-3">
          <CardContent className="space-y-1">
            <p className="text-xs text-muted-foreground">Cost vs Baseline</p>
            <p className="font-mono text-lg font-semibold tabular-nums">
              ${detail.cost_usd.toFixed(6)}
            </p>
            <p className="text-xs text-emerald-600 dark:text-emerald-400 tabular-nums">
              Saved ${detail.savings_usd.toFixed(5)} vs ${detail.baseline_cost_usd.toFixed(4)}
            </p>
          </CardContent>
        </Card>
        <Card className="py-3">
          <CardContent className="space-y-1">
            <p className="text-xs text-muted-foreground">End-to-End Latency</p>
            <p className="font-mono text-lg font-semibold tabular-nums">{detail.latency_ms} ms</p>
            <p className="text-xs text-muted-foreground tabular-nums">
              Router overhead: {detail.router_overhead_ms} ms
            </p>
          </CardContent>
        </Card>
        <Card className="py-3">
          <CardContent className="space-y-1">
            <p className="text-xs text-muted-foreground">Flags &amp; Tools</p>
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
