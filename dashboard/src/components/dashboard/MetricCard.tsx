import type { LucideIcon } from 'lucide-react'
import { Card, CardContent } from '@/components/ui/card'
import { cn } from 'cn'

interface MetricCardProps {
  label: string
  value: string
  subtext?: string
  delta?: string
  deltaTone?: 'positive' | 'negative' | 'neutral'
  icon: LucideIcon
  accentClass?: string
}

export function MetricCard({
  label,
  value,
  subtext,
  delta,
  deltaTone = 'neutral',
  icon: Icon,
  accentClass = 'bg-primary/10 text-primary',
}: MetricCardProps) {
  return (
    <Card className="py-4">
      <CardContent className="flex items-start justify-between gap-3">
        <div className="min-w-0 space-y-1">
          <p className="text-xs font-medium text-muted-foreground">{label}</p>
          <p className="tabular-nums text-2xl font-semibold tracking-tight">{value}</p>
          {(subtext || delta) && (
            <div className="flex flex-wrap items-center gap-1.5 pt-0.5 text-xs">
              {delta && (
                <span
                  className={cn(
                    'font-medium tabular-nums',
                    deltaTone === 'positive' && 'text-emerald-600 dark:text-emerald-400',
                    deltaTone === 'negative' && 'text-rose-600 dark:text-rose-400',
                    deltaTone === 'neutral' && 'text-muted-foreground'
                  )}
                >
                  {delta}
                </span>
              )}
              {subtext && <span className="truncate text-muted-foreground">{subtext}</span>}
            </div>
          )}
        </div>
        <div className={cn('flex size-9 shrink-0 items-center justify-center rounded-lg', accentClass)}>
          <Icon className="size-4" />
        </div>
      </CardContent>
    </Card>
  )
}
