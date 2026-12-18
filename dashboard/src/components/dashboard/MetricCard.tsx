import * as React from 'react'
import {
  ArrowDownRight,
  ArrowUpRight,
  Minus,
  TrendingDown,
  TrendingUp,
  type LucideIcon,
} from 'lucide-react'
import { Card, CardContent } from '@/components/ui/card'
import { NumberTicker } from '@/components/dashboard/NumberTicker'
import { cn } from 'cn'

export type MetricRowTheme = 'cyan' | 'violet' | 'amber'
export type MetricCardVariant = 'default' | 'overview-glass' | 'accent-border'

interface MetricCardProps {
  label: string
  value: string
  numericValue?: number
  decimals?: number
  prefix?: string
  suffix?: string
  subtext?: string
  delta?: string
  deltaTone?: 'positive' | 'negative' | 'neutral'
  comparisonLabel?: string
  trendDirection?: 'up' | 'down' | 'flat'
  gaugePercent?: number | null
  rowTheme?: MetricRowTheme
  variant?: MetricCardVariant
  icon: LucideIcon
  accentClass?: string
  spotlight?: boolean
}

const ROW_THEME_STYLES: Record<
  MetricRowTheme,
  {
    surface: string
    iconBadge: string
    gaugeStroke: string
    glowHover: string
  }
> = {
  cyan: {
    surface:
      'border-cyan-500/25 bg-[linear-gradient(180deg,rgba(6,182,212,0.09)_0%,rgba(255,255,255,0.96)_60%)] dark:border-cyan-400/25 dark:bg-[linear-gradient(180deg,rgba(6,182,212,0.16)_0%,rgba(12,17,24,0.94)_56%,rgba(8,10,14,0.98)_100%)] dark:shadow-[0_0_24px_-10px_rgba(34,211,238,0.28)]',
    glowHover:
      'hover:border-cyan-500/45 dark:hover:border-cyan-400/50 dark:hover:shadow-[0_0_30px_-6px_rgba(34,211,238,0.45)]',
    iconBadge:
      'border-cyan-500/25 bg-cyan-500/12 text-cyan-600 dark:border-cyan-400/25 dark:bg-cyan-400/12 dark:text-cyan-300',
    gaugeStroke: 'text-cyan-500 dark:text-cyan-400',
  },
  violet: {
    surface:
      'border-violet-500/25 bg-[linear-gradient(180deg,rgba(139,92,246,0.09)_0%,rgba(255,255,255,0.96)_60%)] dark:border-violet-400/25 dark:bg-[linear-gradient(180deg,rgba(139,92,246,0.17)_0%,rgba(15,12,24,0.94)_56%,rgba(9,9,13,0.98)_100%)] dark:shadow-[0_0_24px_-10px_rgba(167,139,250,0.28)]',
    glowHover:
      'hover:border-violet-500/45 dark:hover:border-violet-400/50 dark:hover:shadow-[0_0_30px_-6px_rgba(167,139,250,0.45)]',
    iconBadge:
      'border-violet-500/25 bg-violet-500/12 text-violet-600 dark:border-violet-400/25 dark:bg-violet-400/12 dark:text-violet-300',
    gaugeStroke: 'text-violet-500 dark:text-violet-400',
  },
  amber: {
    surface:
      'border-amber-500/25 bg-[linear-gradient(180deg,rgba(245,158,11,0.09)_0%,rgba(255,255,255,0.96)_60%)] dark:border-amber-400/25 dark:bg-[linear-gradient(180deg,rgba(245,158,11,0.16)_0%,rgba(20,14,10,0.94)_56%,rgba(10,9,8,0.98)_100%)] dark:shadow-[0_0_24px_-10px_rgba(251,191,36,0.26)]',
    glowHover:
      'hover:border-amber-500/45 dark:hover:border-amber-400/50 dark:hover:shadow-[0_0_30px_-6px_rgba(251,191,36,0.42)]',
    iconBadge:
      'border-amber-500/25 bg-amber-500/12 text-amber-600 dark:border-amber-400/25 dark:bg-amber-400/12 dark:text-amber-300',
    gaugeStroke: 'text-amber-500 dark:text-amber-400',
  },
}

const OVERVIEW_ACCENT_STYLES: Record<
  MetricRowTheme,
  {
    surface: string
    iconBadge: string
  }
> = {
  cyan: {
    surface:
      'border border-cyan-500/30 bg-[linear-gradient(180deg,rgba(6,182,212,0.12)_0%,rgba(255,255,255,0.98)_65%)] shadow-sm hover:border-cyan-500/60 hover:shadow-md dark:border-cyan-400/30 dark:bg-[linear-gradient(180deg,rgba(14,116,144,0.34)_0%,rgba(11,36,48,0.88)_48%,rgba(8,14,20,0.98)_100%)] dark:shadow-[0_6px_22px_-10px_rgba(6,182,212,0.34),0_4px_14px_-6px_rgba(0,0,0,0.75)] dark:hover:border-cyan-300/60 dark:hover:shadow-[0_10px_28px_-8px_rgba(6,182,212,0.5),0_6px_18px_-6px_rgba(0,0,0,0.85)]',
    iconBadge:
      'border-cyan-500/25 bg-cyan-500/15 text-cyan-600 dark:border-cyan-400/30 dark:bg-cyan-500/20 dark:text-cyan-300',
  },
  violet: {
    surface:
      'border border-violet-500/30 bg-[linear-gradient(180deg,rgba(139,92,246,0.12)_0%,rgba(255,255,255,0.98)_65%)] shadow-sm hover:border-violet-500/60 hover:shadow-md dark:border-violet-400/30 dark:bg-[linear-gradient(180deg,rgba(109,40,217,0.34)_0%,rgba(30,17,56,0.88)_48%,rgba(12,9,20,0.98)_100%)] dark:shadow-[0_6px_22px_-10px_rgba(139,92,246,0.34),0_4px_14px_-6px_rgba(0,0,0,0.75)] dark:hover:border-violet-300/60 dark:hover:shadow-[0_10px_28px_-8px_rgba(139,92,246,0.5),0_6px_18px_-6px_rgba(0,0,0,0.85)]',
    iconBadge:
      'border-violet-500/25 bg-violet-500/15 text-violet-600 dark:border-violet-400/30 dark:bg-violet-500/20 dark:text-violet-300',
  },
  amber: {
    surface:
      'border border-amber-500/30 bg-[linear-gradient(180deg,rgba(245,158,11,0.12)_0%,rgba(255,255,255,0.98)_65%)] shadow-sm hover:border-amber-500/60 hover:shadow-md dark:border-amber-400/30 dark:bg-[linear-gradient(180deg,rgba(180,83,9,0.34)_0%,rgba(46,24,10,0.88)_48%,rgba(16,11,7,0.98)_100%)] dark:shadow-[0_6px_22px_-10px_rgba(245,158,11,0.32),0_4px_14px_-6px_rgba(0,0,0,0.75)] dark:hover:border-amber-300/60 dark:hover:shadow-[0_10px_28px_-8px_rgba(245,158,11,0.48),0_6px_18px_-6px_rgba(0,0,0,0.85)]',
    iconBadge:
      'border-amber-500/25 bg-amber-500/15 text-amber-600 dark:border-amber-400/30 dark:bg-amber-500/20 dark:text-amber-300',
  },
}

function MiniGaugeRing({
  percent,
  direction = 'flat',
  strokeClass,
  compact = false,
}: {
  percent?: number | null
  direction: 'up' | 'down' | 'flat'
  strokeClass: string
  compact?: boolean
}) {
  const radius = 14
  const circumference = 2 * Math.PI * radius
  const clamped =
    percent !== null && percent !== undefined && !Number.isNaN(percent)
      ? Math.max(0, Math.min(100, percent))
      : null

  const prefersReduced =
    typeof window !== 'undefined' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches

  const [mounted, setMounted] = React.useState(prefersReduced)

  React.useEffect(() => {
    if (prefersReduced) return
    const raf = requestAnimationFrame(() => setMounted(true))
    return () => cancelAnimationFrame(raf)
  }, [prefersReduced])

  const effectivePercent = clamped === null ? 0 : mounted ? clamped : 0
  const strokeDashoffset = circumference - (effectivePercent / 100) * circumference

  const ArrowIcon =
    direction === 'up'
      ? ArrowUpRight
      : direction === 'down'
        ? ArrowDownRight
        : Minus

  return (
    <div
      className={cn(
        'relative flex shrink-0 items-center justify-center',
        compact ? 'size-8' : 'size-9',
        strokeClass
      )}
      aria-label={clamped !== null ? `Gauge ${clamped.toFixed(0)}%` : 'Gauge unavailable'}
    >
      <svg
        className={cn('-rotate-90', compact ? 'size-8' : 'size-9')}
        viewBox="0 0 36 36"
        aria-hidden="true"
      >
        <circle
          cx="18"
          cy="18"
          r={radius}
          fill="none"
          stroke="currentColor"
          strokeWidth="2.5"
          className="opacity-15"
        />
        {clamped !== null && (
          <circle
            cx="18"
            cy="18"
            r={radius}
            fill="none"
            stroke="currentColor"
            strokeWidth="2.5"
            strokeLinecap="round"
            strokeDasharray={circumference}
            strokeDashoffset={strokeDashoffset}
            className="transition-[stroke-dashoffset] duration-700 ease-out motion-reduce:transition-none"
          />
        )}
      </svg>
      <ArrowIcon className="absolute size-3.5" aria-hidden="true" />
    </div>
  )
}

export function MetricCard({
  label,
  value,
  numericValue,
  decimals = 0,
  prefix = '',
  suffix = '',
  subtext,
  delta,
  deltaTone = 'neutral',
  comparisonLabel,
  trendDirection,
  gaugePercent,
  rowTheme = 'cyan',
  variant = 'default',
  icon: Icon,
  accentClass,
}: MetricCardProps) {
  const theme = ROW_THEME_STYLES[rowTheme]
  const isOverviewGlass = variant === 'overview-glass'
  const isAccentBorder = variant === 'accent-border'
  const isCompact = isOverviewGlass || isAccentBorder
  const resolvedDirection: 'up' | 'down' | 'flat' =
    trendDirection ??
    (deltaTone === 'positive' ? 'up' : deltaTone === 'negative' ? 'down' : 'flat')

  const TrendIcon =
    resolvedDirection === 'up'
      ? TrendingUp
      : resolvedDirection === 'down'
        ? TrendingDown
        : Minus

  const overviewTheme = OVERVIEW_ACCENT_STYLES[rowTheme]
  const overviewGaugeColor =
    deltaTone === 'positive'
      ? 'text-emerald-500 dark:text-emerald-400'
      : deltaTone === 'negative'
        ? 'text-rose-500 dark:text-rose-400'
        : theme.gaugeStroke

  return (
    <Card
      className={cn(
        'h-full rounded-xl py-0 ring-0 transition-all duration-200 ease-out hover:-translate-y-0.5',
        isAccentBorder
          ? overviewTheme.surface
          : isOverviewGlass
            ? 'border border-black/10 bg-white/65 shadow-[0_6px_18px_-10px_rgba(0,0,0,0.22)] backdrop-blur-md hover:border-black/20 dark:border-white/[0.08] dark:bg-white/[0.035] dark:shadow-[0_8px_22px_-12px_rgba(0,0,0,0.65)] dark:hover:border-white/[0.18] dark:hover:bg-white/[0.05]'
            : cn('border', theme.surface, theme.glowHover)
      )}
    >
      <CardContent
        className={cn(
          'flex h-full flex-col justify-between',
          isCompact ? 'p-3.5' : 'p-4'
        )}
      >
        {/* Top section: translucent icon badge (left) + circular mini gauge ring (right) */}
        <div className="flex items-center justify-between gap-2.5">
          <div
            className={cn(
              'flex shrink-0 items-center justify-center rounded-lg border backdrop-blur-sm transition-transform duration-200',
              isCompact ? 'size-8' : 'size-9 group-hover/card:scale-105',
              isAccentBorder
                ? overviewTheme.iconBadge
                : (accentClass ?? theme.iconBadge)
            )}
          >
            <Icon className={isCompact ? 'size-3.5' : 'size-4'} />
          </div>

          <MiniGaugeRing
            percent={gaugePercent}
            direction={resolvedDirection}
            strokeClass={isAccentBorder ? overviewGaugeColor : theme.gaugeStroke}
            compact={isCompact}
          />
        </div>

        {/* Middle section: muted label, large bold white metric value, optional description */}
        <div className={cn(isCompact ? 'mt-2.5 space-y-0.5' : 'mt-4 space-y-1')}>
          <p className="text-[11px] font-medium text-muted-foreground">{label}</p>
          <p
            className={cn(
              'tabular-nums font-bold tracking-tight text-foreground',
              isCompact ? 'text-xl sm:text-[1.45rem]' : 'text-2xl sm:text-[1.65rem]'
            )}
          >
            {numericValue !== undefined ? (
              <NumberTicker
                value={numericValue}
                decimals={decimals}
                prefix={prefix}
                suffix={suffix}
              />
            ) : (
              value
            )}
          </p>
          {subtext && (
            <p className="truncate text-[11px] text-muted-foreground/85">{subtext}</p>
          )}
        </div>

        {/* Bottom section: horizontal divider + comparison period (left) & delta (right) */}
        <div
          className={cn(
            'border-t border-border/70 dark:border-white/[0.1]',
            isCompact ? 'mt-3 pt-2' : 'mt-4 pt-2.5'
          )}
        >
          {isAccentBorder ? (
            <div className="flex items-center justify-between gap-2 text-[11px]">
              <span className="truncate text-muted-foreground">
                {comparisonLabel ?? '24h window'}
              </span>
              <span
                className={cn(
                  'inline-flex shrink-0 items-center gap-1 font-semibold tabular-nums',
                  deltaTone === 'positive' && 'text-emerald-600 dark:text-emerald-400',
                  deltaTone === 'negative' && 'text-rose-600 dark:text-rose-400',
                  deltaTone === 'neutral' && 'text-muted-foreground'
                )}
              >
                <TrendIcon className="size-3 shrink-0" aria-hidden="true" />
                <span>{delta ?? '—'}</span>
              </span>
            </div>
          ) : (
            <div className="flex items-center justify-between gap-2 text-[11px]">
              <span
                className={cn(
                  'inline-flex items-center gap-1 font-medium tabular-nums',
                  deltaTone === 'positive' && 'text-emerald-600 dark:text-emerald-400',
                  deltaTone === 'negative' && 'text-rose-600 dark:text-rose-400',
                  deltaTone === 'neutral' && 'text-muted-foreground'
                )}
              >
                <TrendIcon className="size-3 shrink-0" aria-hidden="true" />
                <span>{delta ?? '—'}</span>
              </span>
              {comparisonLabel && (
                <span className="truncate text-[11px] text-muted-foreground">
                  {comparisonLabel}
                </span>
              )}
            </div>
          )}
        </div>
      </CardContent>
    </Card>
  )
}
