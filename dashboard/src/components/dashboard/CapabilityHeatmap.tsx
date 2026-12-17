import * as React from 'react'
import { AlertTriangle } from 'lucide-react'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import type { CapabilityCell, TaskClass } from '@/types/routellm'
import { cn } from 'cn'

interface CapabilityHeatmapProps {
  cells: CapabilityCell[]
}

const TASK_LABELS: Record<TaskClass, string> = {
  qa_simple: 'QA Simple',
  summarize: 'Summarize',
  extract: 'Extract',
  classify: 'Classify',
  rewrite: 'Rewrite',
  code: 'Code',
  math: 'Math',
  reasoning: 'Reasoning',
  planning_design: 'Planning',
  chat: 'Chat',
  other: 'Other',
}

function getHeatTone(q: number, degraded: boolean): string {
  if (degraded) {
    return 'bg-rose-500/20 text-rose-800 border-rose-500/40 dark:text-rose-200'
  }
  if (q >= 0.9) return 'bg-emerald-500/20 text-emerald-900 border-emerald-500/30 dark:text-emerald-200'
  if (q >= 0.8) return 'bg-sky-500/15 text-sky-900 border-sky-500/30 dark:text-sky-200'
  if (q >= 0.65) return 'bg-amber-500/15 text-amber-900 border-amber-500/30 dark:text-amber-200'
  return 'bg-rose-500/12 text-rose-800 border-rose-500/25 dark:text-rose-300'
}

export function CapabilityHeatmap({ cells }: CapabilityHeatmapProps) {
  const [bucket, setBucket] = React.useState<'low' | 'mid' | 'high'>('mid')

  const filtered = React.useMemo(
    () => cells.filter((c) => c.bucket === bucket),
    [cells, bucket]
  )

  const models = React.useMemo(
    () => Array.from(new Set(filtered.map((c) => c.model_id))),
    [filtered]
  )
  const tasks = React.useMemo(
    () => Array.from(new Set(filtered.map((c) => c.task_class))),
    [filtered]
  )

  const cellMap = React.useMemo(() => {
    const map = new Map<string, CapabilityCell>()
    for (const c of filtered) {
      map.set(`${c.model_id}:${c.task_class}`, c)
    }
    return map
  }, [filtered])

  return (
    <Card>
      <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <CardTitle>Capability Heatmap (Model &times; Task Class)</CardTitle>
          <CardDescription>
            Bayesian Beta posterior quality q_hat with shrinkage by difficulty bucket
          </CardDescription>
        </div>
        <Tabs value={bucket} onValueChange={(v) => setBucket(v as 'low' | 'mid' | 'high')}>
          <TabsList>
            <TabsTrigger value="low">Low (&le;0.35)</TabsTrigger>
            <TabsTrigger value="mid">Mid (0.35-0.65)</TabsTrigger>
            <TabsTrigger value="high">High (&gt;0.65)</TabsTrigger>
          </TabsList>
        </Tabs>
      </CardHeader>
      <CardContent>
        <div className="overflow-x-auto">
          <table className="w-full border-collapse text-xs">
            <thead>
              <tr>
                <th className="py-2 pr-3 text-left font-medium text-muted-foreground">Model</th>
                {tasks.map((t) => (
                  <th key={t} className="px-1.5 py-2 text-center font-medium text-muted-foreground">
                    {TASK_LABELS[t] ?? t}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {models.map((modelId) => (
                <tr key={modelId} className="border-t border-border/60">
                  <td className="py-2 pr-3 font-mono font-medium whitespace-nowrap">{modelId}</td>
                  {tasks.map((task) => {
                    const cell = cellMap.get(`${modelId}:${task}`)
                    if (!cell) {
                      return (
                        <td key={task} className="p-1 text-center text-muted-foreground">
                          -
                        </td>
                      )
                    }
                    return (
                      <td key={task} className="p-1">
                        <div
                          title={`q_hat=${cell.q_hat.toFixed(2)} | alpha=${cell.alpha}, beta=${cell.beta} | n=${cell.n_obs}${cell.degraded ? ' | DRIFT DEGRADED (x0.90)' : ''}`}
                          className={cn(
                            'flex flex-col items-center justify-center rounded-md border px-2 py-1.5 transition-colors',
                            getHeatTone(cell.q_hat, cell.degraded)
                          )}
                        >
                          <div className="flex items-center gap-1 font-mono font-semibold tabular-nums">
                            {cell.q_hat.toFixed(2)}
                            {cell.degraded && <AlertTriangle className="size-3" />}
                          </div>
                          <span className="text-[10px] opacity-75 tabular-nums">n={cell.n_obs}</span>
                        </div>
                      </td>
                    )
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </CardContent>
    </Card>
  )
}
