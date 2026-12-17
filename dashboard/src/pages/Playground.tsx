import * as React from 'react'
import { Play, Sparkles } from 'lucide-react'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { DecisionTracePanel } from '@/components/dashboard/DecisionTracePanel'
import { ShimmerButton, ShineBorder } from '@/components/dashboard/MagicPrimitives'
import { NumberTicker } from '@/components/dashboard/NumberTicker'
import { TierBadge } from '@/components/dashboard/StatusBadges'
import { POLICY_PROFILES } from '@/lib/mock-data'
import { runPlaygroundRequest } from '@/lib/api'
import type {
  PlaygroundExplainResponse,
  PolicyProfile,
  PrivacyClass,
} from '@/types/routellm'

const SAMPLE_PROMPTS = [
  {
    label: 'Simple QA',
    prompt: 'What is the difference between HTTP 429 and HTTP 503 status codes?',
    privacy: 'PUBLIC' as PrivacyClass,
  },
  {
    label: 'Complex Code',
    prompt:
      'Write a thread-safe Python async circuit breaker using sliding window error rates and half-open probe recovery.',
    privacy: 'INTERNAL' as PrivacyClass,
  },
  {
    label: 'Restricted PII',
    prompt:
      'Summarize the customer SSN 123-45-6789 settlement discrepancy report without leaving local infrastructure.',
    privacy: 'RESTRICTED' as PrivacyClass,
  },
  {
    label: 'Math + Tool',
    prompt: 'Calculate the compound growth of 15000 at 7.5% annual yield over 8 years.',
    privacy: 'PUBLIC' as PrivacyClass,
  },
]

export default function Playground() {
  const [prompt, setPrompt] = React.useState(SAMPLE_PROMPTS[0].prompt)
  const [profile, setProfile] = React.useState<PolicyProfile>('balanced')
  const [privacyHint, setPrivacyHint] = React.useState<PrivacyClass>('PUBLIC')
  const [maxTokens, setMaxTokens] = React.useState(512)
  const [deadlineMs, setDeadlineMs] = React.useState<string>('')
  const [loading, setLoading] = React.useState(false)
  const [result, setResult] = React.useState<PlaygroundExplainResponse | null>(null)

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!prompt.trim()) return
    setLoading(true)
    try {
      const parsedDeadline = deadlineMs.trim() ? Number(deadlineMs) : undefined
      const res = await runPlaygroundRequest({
        prompt,
        profile,
        privacyHint,
        maxTokens,
        deadlineMs: parsedDeadline && !Number.isNaN(parsedDeadline) ? parsedDeadline : undefined,
      })
      setResult(res)
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="space-y-6">
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <Sparkles className="size-4 text-primary" />
            Route &amp; Explain Playground
          </CardTitle>
          <CardDescription>
            Send a prompt through /v1/chat/completions + /v1/route/explain and compare cost vs always-large baseline
          </CardDescription>
        </CardHeader>
        <CardContent>
          <form onSubmit={handleSubmit} className="space-y-4">
            <div className="flex flex-wrap gap-2">
              {SAMPLE_PROMPTS.map((sample) => (
                <Button
                  key={sample.label}
                  type="button"
                  variant="outline"
                  size="xs"
                  onClick={() => {
                    setPrompt(sample.prompt)
                    setPrivacyHint(sample.privacy)
                  }}
                >
                  {sample.label}
                </Button>
              ))}
            </div>

            <div className="space-y-1.5">
              <Label htmlFor="playground-prompt">Prompt</Label>
              <textarea
                id="playground-prompt"
                rows={4}
                value={prompt}
                onChange={(e) => setPrompt(e.target.value)}
                placeholder="Enter a prompt to route..."
                className="w-full rounded-lg border border-input bg-transparent px-3 py-2 text-sm outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 dark:bg-input/30"
              />
            </div>

            <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
              <div className="space-y-1.5">
                <Label>Policy Profile</Label>
                <Select
                  value={profile}
                  onValueChange={(v) => setProfile((v as PolicyProfile) ?? 'balanced')}
                >
                  <SelectTrigger className="w-full">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {Object.entries(POLICY_PROFILES).map(([key, cfg]) => (
                      <SelectItem key={key} value={key}>
                        {cfg.label} (tau={cfg.tau.toFixed(2)})
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>

              <div className="space-y-1.5">
                <Label>Privacy Classification</Label>
                <Select
                  value={privacyHint}
                  onValueChange={(v) => setPrivacyHint((v as PrivacyClass) ?? 'PUBLIC')}
                >
                  <SelectTrigger className="w-full">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="PUBLIC">PUBLIC</SelectItem>
                    <SelectItem value="INTERNAL">INTERNAL</SelectItem>
                    <SelectItem value="SENSITIVE">SENSITIVE</SelectItem>
                    <SelectItem value="RESTRICTED">RESTRICTED (Local Only)</SelectItem>
                  </SelectContent>
                </Select>
              </div>

              <div className="space-y-1.5">
                <Label htmlFor="max-tokens">Max Tokens</Label>
                <Input
                  id="max-tokens"
                  type="number"
                  min={32}
                  max={4096}
                  value={maxTokens}
                  onChange={(e) => setMaxTokens(Number(e.target.value) || 512)}
                />
              </div>

              <div className="space-y-1.5">
                <Label htmlFor="deadline-ms">Deadline Header (ms, optional)</Label>
                <Input
                  id="deadline-ms"
                  type="number"
                  min={200}
                  placeholder="e.g. 300"
                  value={deadlineMs}
                  onChange={(e) => setDeadlineMs(e.target.value)}
                />
              </div>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
              <p className="text-xs text-muted-foreground">
                {POLICY_PROFILES[profile].description}
              </p>
              <ShimmerButton type="submit" disabled={loading || !prompt.trim()}>
                <Play className="size-3.5" />
                {loading ? 'Routing...' : 'Run Route & Explain'}
              </ShimmerButton>
            </div>
          </form>
        </CardContent>
      </Card>

      {result && (
        <div className="animate-page-enter space-y-4">
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <ShineBorder tone="primary">
              <Card className="h-full border-0 py-3 ring-0">
                <CardContent className="space-y-1">
                  <p className="text-xs text-muted-foreground">Selected Model</p>
                  <div className="flex items-center gap-2">
                    <span className="font-mono text-lg font-semibold">{result.meta.model_id}</span>
                    <TierBadge tier={result.meta.tier} />
                  </div>
                </CardContent>
              </Card>
            </ShineBorder>
            <Card className="py-3">
              <CardContent className="space-y-1">
                <p className="text-xs text-muted-foreground">Actual Cost</p>
                <p className="font-mono text-lg font-semibold tabular-nums">
                  ${result.meta.cost_usd.toFixed(6)}
                </p>
                <p className="text-xs text-muted-foreground tabular-nums">
                  Baseline: ${result.meta.baseline_cost_usd.toFixed(6)}
                </p>
              </CardContent>
            </Card>
            <Card className="py-3">
              <CardContent className="space-y-1">
                <p className="text-xs text-muted-foreground">Cost Savings</p>
                <p className="font-mono text-lg font-semibold text-emerald-600 dark:text-emerald-400 tabular-nums">
                  ${result.meta.savings_usd.toFixed(6)}
                </p>
                <p className="text-xs text-muted-foreground tabular-nums">
                  {(
                    (result.meta.savings_usd / Math.max(result.meta.baseline_cost_usd, 1e-9)) *
                    100
                  ).toFixed(1)}
                  % saved vs ext-large
                </p>
              </CardContent>
            </Card>
            <Card className="py-3">
              <CardContent className="space-y-1">
                <p className="text-xs text-muted-foreground">Latency &amp; Flags</p>
                <p className="font-mono text-lg font-semibold tabular-nums">
                  <NumberTicker value={result.meta.latency_ms} suffix=" ms" />
                </p>
                <div className="flex flex-wrap gap-1">
                  {result.meta.flags.length === 0 ? (
                    <Badge variant="outline" className="text-[10px]">
                      {result.meta.hops} hop
                    </Badge>
                  ) : (
                    result.meta.flags.map((f) => (
                      <Badge key={f} variant="secondary" className="font-mono text-[10px]">
                        {f}
                      </Badge>
                    ))
                  )}
                </div>
              </CardContent>
            </Card>
          </div>

          <Card>
            <CardHeader>
              <CardTitle className="text-sm">Assistant Response (Escaped Text)</CardTitle>
              <CardDescription>Request ID: {result.request_id}</CardDescription>
            </CardHeader>
            <CardContent>
              <pre className="whitespace-pre-wrap rounded-lg border bg-muted/40 p-3 font-mono text-xs leading-relaxed">
                {result.answer}
              </pre>
            </CardContent>
          </Card>

          <DecisionTracePanel analysis={result.analysis} decision={result.decision} />
        </div>
      )}
    </div>
  )
}
