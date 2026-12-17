import { AlertCircle, CheckCircle2, ShieldAlert, XCircle } from 'lucide-react'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import type {
  AnalysisSummary,
  EvaluationTrace,
  ModelCallTrace,
  RouteDecision,
} from '@/types/routellm'
import { PrivacyBadge } from '@/components/dashboard/StatusBadges'
import { cn } from 'cn'

interface DecisionTracePanelProps {
  analysis: AnalysisSummary
  decision: RouteDecision
  calls?: ModelCallTrace[]
  evaluations?: EvaluationTrace[]
}

export function DecisionTracePanel({
  analysis,
  decision,
  calls = [],
  evaluations = [],
}: DecisionTracePanelProps) {
  return (
    <div className="space-y-4">
      <div className="grid gap-4 md:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>Request Analysis (M3)</CardTitle>
            <CardDescription>
              Analyzer {analysis.analyzer_version} &middot; Decision {decision.decision_id}
            </CardDescription>
          </CardHeader>
          <CardContent className="grid grid-cols-2 gap-3 text-xs">
            <div className="rounded-lg border bg-muted/30 p-2.5">
              <p className="text-muted-foreground">Task Class</p>
              <p className="mt-1 font-mono font-semibold">{analysis.task_class}</p>
            </div>
            <div className="rounded-lg border bg-muted/30 p-2.5">
              <p className="text-muted-foreground">Difficulty</p>
              <p className="mt-1 font-mono font-semibold tabular-nums">
                {analysis.difficulty.toFixed(2)} (
                {analysis.difficulty <= 0.35
                  ? 'low'
                  : analysis.difficulty <= 0.65
                    ? 'mid'
                    : 'high'}
                )
              </p>
            </div>
            <div className="rounded-lg border bg-muted/30 p-2.5">
              <p className="text-muted-foreground">Privacy Class</p>
              <div className="mt-1">
                <PrivacyBadge privacy={analysis.privacy} />
              </div>
            </div>
            <div className="rounded-lg border bg-muted/30 p-2.5">
              <p className="text-muted-foreground">Token Estimate</p>
              <p className="mt-1 font-mono font-semibold tabular-nums">
                {analysis.est_input_tokens} in / {analysis.est_output_tokens} out
              </p>
            </div>
            <div className="col-span-2 flex flex-wrap items-center gap-2 pt-1">
              <Badge variant="outline">Intent: {analysis.intent}</Badge>
              {analysis.has_code && <Badge variant="secondary">has_code</Badge>}
              {analysis.has_math && <Badge variant="secondary">has_math</Badge>}
              {analysis.pii_redacted_count > 0 && (
                <Badge variant="outline" className="border-amber-500/40 text-amber-600 dark:text-amber-300">
                  {analysis.pii_redacted_count} PII redacted
                </Badge>
              )}
              {analysis.needs_tools.map((t) => (
                <Badge key={t} variant="secondary">
                  tool:{t}
                </Badge>
              ))}
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>Hard-Filter Rejections</CardTitle>
            <CardDescription>
              Models eliminated before utility ranking (H1-H6 &amp; quality floor)
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-2">
            {decision.rejected.length === 0 ? (
              <div className="flex items-center gap-2 rounded-lg border border-dashed p-4 text-xs text-muted-foreground">
                <CheckCircle2 className="size-4 text-emerald-500" />
                No candidates rejected by hard policy filters.
              </div>
            ) : (
              decision.rejected.map((rej, idx) => (
                <div
                  key={`${rej.model_id}-${rej.code}-${idx}`}
                  className="flex items-start justify-between gap-3 rounded-lg border bg-muted/20 px-3 py-2 text-xs"
                >
                  <div className="flex items-start gap-2">
                    <ShieldAlert className="mt-0.5 size-3.5 shrink-0 text-rose-500" />
                    <div>
                      <p className="font-mono font-semibold">{rej.model_id}</p>
                      <p className="text-muted-foreground">{rej.detail}</p>
                    </div>
                  </div>
                  <Badge variant="destructive" className="font-mono text-[10px]">
                    {rej.code}
                  </Badge>
                </div>
              ))
            )}
          </CardContent>
        </Card>
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Ranked Candidates (Utility Scoring)</CardTitle>
          <CardDescription>
            Router {decision.router_version} &middot; Policy {decision.policy_version}
            {decision.explore ? ' · Thompson Explore' : ' · Exploit'}
            {decision.below_floor ? ' · Below Quality Floor' : ''}
          </CardDescription>
        </CardHeader>
        <CardContent>
          {decision.ranked.length === 0 ? (
            <p className="text-xs text-muted-foreground">
              No candidates scored (request terminated prior to routing).
            </p>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-xs">
                <thead>
                  <tr className="border-b text-left text-muted-foreground">
                    <th className="py-2 pr-4 font-medium">Model</th>
                    <th className="py-2 pr-4 font-medium">Posterior q_hat</th>
                    <th className="py-2 pr-4 font-medium">Est Cost</th>
                    <th className="py-2 pr-4 font-medium">Worst-Case Cap</th>
                    <th className="py-2 pr-4 font-medium">Est Latency</th>
                    <th className="py-2 font-medium">Utility Score</th>
                  </tr>
                </thead>
                <tbody>
                  {decision.ranked.map((cand) => {
                    const isChosen = cand.model_id === decision.chosen_model_id
                    return (
                      <tr
                        key={cand.model_id}
                        className={cn(
                          'border-b last:border-0',
                          isChosen && 'bg-primary/5 font-medium'
                        )}
                      >
                        <td className="py-2.5 pr-4 font-mono">
                          <div className="flex items-center gap-2">
                            <span>{cand.model_id}</span>
                            {isChosen && (
                              <Badge className="h-4 px-1.5 text-[10px]">Chosen</Badge>
                            )}
                          </div>
                        </td>
                        <td className="py-2.5 pr-4 font-mono tabular-nums">
                          {cand.q_hat.toFixed(3)}
                        </td>
                        <td className="py-2.5 pr-4 font-mono tabular-nums">
                          ${cand.cost_est.toFixed(6)}
                        </td>
                        <td className="py-2.5 pr-4 font-mono tabular-nums">
                          ${cand.cost_worst.toFixed(6)}
                        </td>
                        <td className="py-2.5 pr-4 font-mono tabular-nums">
                          {cand.latency_est_ms} ms
                        </td>
                        <td className="py-2.5 font-mono font-semibold tabular-nums">
                          {cand.utility.toFixed(3)}
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          )}
        </CardContent>
      </Card>

      {calls.length > 0 && (
        <Card>
          <CardHeader>
            <CardTitle>Execution Hops &amp; Sync Gate</CardTitle>
            <CardDescription>
              Deterministic gate checks (&lt;5 ms) and fallback hop progression
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-3">
            {calls.map((call) => (
              <div
                key={call.hop}
                className="flex flex-col justify-between gap-3 rounded-lg border p-3 text-xs sm:flex-row sm:items-center"
              >
                <div className="flex items-start gap-2.5">
                  {call.gate_accept && !call.error_code ? (
                    <CheckCircle2 className="mt-0.5 size-4 shrink-0 text-emerald-500" />
                  ) : call.error_code ? (
                    <XCircle className="mt-0.5 size-4 shrink-0 text-rose-500" />
                  ) : (
                    <AlertCircle className="mt-0.5 size-4 shrink-0 text-amber-500" />
                  )}
                  <div>
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-semibold">Hop {call.hop}</span>
                      <span className="font-mono font-semibold">{call.model_id}</span>
                      <Badge variant="outline" className="font-mono text-[10px]">
                        {call.finish_reason}
                      </Badge>
                      {call.error_code && (
                        <Badge variant="destructive" className="font-mono text-[10px]">
                          {call.error_code}
                        </Badge>
                      )}
                      {call.gate_reasons.map((reason) => (
                        <Badge
                          key={reason}
                          variant="outline"
                          className="border-amber-500/40 bg-amber-500/10 font-mono text-[10px] text-amber-700 dark:text-amber-300"
                        >
                          GATE: {reason}
                        </Badge>
                      ))}
                    </div>
                    <p className="mt-1 text-muted-foreground">
                      {call.input_tokens} in &rarr; {call.output_tokens} out tokens
                      {call.ttft_ms != null ? ` · TTFT ${call.ttft_ms} ms` : ''}
                    </p>
                  </div>
                </div>
                <div className="flex items-center gap-4 font-mono tabular-nums sm:text-right">
                  <div>
                    <p className="text-muted-foreground">Latency</p>
                    <p className="font-semibold">{call.latency_ms} ms</p>
                  </div>
                  <div>
                    <p className="text-muted-foreground">Cost</p>
                    <p className="font-semibold">${call.cost_usd.toFixed(6)}</p>
                  </div>
                </div>
              </div>
            ))}
          </CardContent>
        </Card>
      )}

      {evaluations.length > 0 && (
        <Card>
          <CardHeader>
            <CardTitle>Async Judge &amp; Objective Evaluations</CardTitle>
            <CardDescription>
              Offline calibration and online posterior evidence updates
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-2">
            {evaluations.map((ev) => (
              <div
                key={ev.id}
                className="flex flex-wrap items-center justify-between gap-2 rounded-lg border bg-muted/20 px-3 py-2 text-xs"
              >
                <div className="flex items-center gap-2">
                  <Badge variant="secondary" className="uppercase text-[10px]">
                    {ev.method}
                  </Badge>
                  <span className="font-mono font-medium">{ev.model_id}</span>
                  {ev.judge_model_id && (
                    <span className="text-muted-foreground">by {ev.judge_model_id}</span>
                  )}
                </div>
                <div className="flex items-center gap-3 font-mono tabular-nums">
                  <span>Score: {ev.score.toFixed(2)}</span>
                  <Badge variant={ev.accepted ? 'default' : 'destructive'} className="text-[10px]">
                    {ev.accepted ? 'ACCEPTED' : 'REJECTED'}
                  </Badge>
                </div>
              </div>
            ))}
          </CardContent>
        </Card>
      )}
    </div>
  )
}
