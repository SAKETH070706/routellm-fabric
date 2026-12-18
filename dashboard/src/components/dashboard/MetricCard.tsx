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

const UNIFIED_SURFACE =
  'border-border bg-card shadow-sm dark:shadow-[0_6px_22px_-12px_rgba(37,99,235,0.2)]'
const UNIFIED_GLOW_HOVER =
  'hover:border-primary/55 hover:shadow-md dark:hover:border-primary/65 dark:hover:shadow-[0_10px_28px_-10px_rgba(59,130,246,0.34)]'
const UNIFIED_ICON_BADGE =
  'border-primary/25 bg-primary/10 text-primary'
const UNIFIED_GAUGE_STROKE = 'text-primary'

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
    surface: UNIFIED_SURFACE,
    glowHover: UNIFIED_GLOW_HOVER,
    iconBadge: UNIFIED_ICON_BADGE,
    gaugeStroke: UNIFIED_GAUGE_STROKE,
  },
  violet: {
    surface: UNIFIED_SURFACE,
    glowHover: UNIFIED_GLOW_HOVER,
    iconBadge: UNIFIED_ICON_BADGE,
    gaugeStroke: UNIFIED_GAUGE_STROKE,
  },
  amber: {
    surface: UNIFIED_SURFACE,
    glowHover: UNIFIED_GLOW_HOVER,
    iconBadge: UNIFIED_ICON_BADGE,
    gaugeStroke: UNIFIED_GAUGE_STROKE,
  },
}

const OVERVIEW_ACCENT_SURFACE =
  'border border-border bg-card shadow-sm hover:border-primary/55 hover:shadow-md dark:bg-card dark:shadow-[0_6px_20px_-10px_rgba(37,99,235,0.18)] dark:hover:border-primary/65 dark:hover:shadow-[0_10px_26px_-10px_rgba(59,130,246,0.34)]'

const OVERVIEW_ACCENT_STYLES: Record<
  MetricRowTheme,
  {
    surface: string
    iconBadge: string
  }
> = {
  cyan: {
    surface: OVERVIEW_ACCENT_SURFACE,
    iconBadge: UNIFIED_ICON_BADGE,
  },
  violet: {
    surface: OVERVIEW_ACCENT_SURFACE,
    iconBadge: UNIFIED_ICON_BADGE,
  },
  amber: {
    surface: OVERVIEW_ACCENT_SURFACE,
    iconBadge: UNIFIED_ICON_BADGE,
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
    deltaTone === 'negative' ? 'text-destructive' : theme.gaugeStroke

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
                  deltaTone === 'positive' && 'text-primary',
                  deltaTone === 'negative' && 'text-destructive',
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
                  deltaTone === 'positive' && 'text-primary',
                  deltaTone === 'negative' && 'text-destructive',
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
