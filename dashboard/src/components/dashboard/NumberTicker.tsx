import * as React from 'react'
import { cn } from 'cn'

interface NumberTickerProps {
  value: number
  decimals?: number
  prefix?: string
  suffix?: string
  durationMs?: number
  className?: string
}

function getPrefersReducedMotion(): boolean {
  return (
    typeof window !== 'undefined' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches
  )
}

/**
 * Magic UI-inspired numeric counter using requestAnimationFrame.
 * Respects prefers-reduced-motion by rendering the target value immediately.
 */
export function NumberTicker({
  value,
  decimals = 0,
  prefix = '',
  suffix = '',
  durationMs = 240,
  className,
}: NumberTickerProps) {
  const prefersReduced = getPrefersReducedMotion()
  const [display, setDisplay] = React.useState(value)
  const prevRef = React.useRef(value)

  React.useEffect(() => {
    if (prefersReduced) {
      prevRef.current = value
      return
    }

    const startValue = prevRef.current === value ? 0 : prevRef.current
    const startTime = performance.now()
    let rafId = 0

    const step = (now: number) => {
      const progress = Math.min(1, (now - startTime) / durationMs)
      const eased = 1 - Math.pow(1 - progress, 3)
      const next = startValue + (value - startValue) * eased
      setDisplay(next)
      if (progress < 1) {
        rafId = requestAnimationFrame(step)
      } else {
        prevRef.current = value
        setDisplay(value)
      }
    }

    rafId = requestAnimationFrame(step)
    return () => cancelAnimationFrame(rafId)
  }, [value, durationMs, prefersReduced])

  const shown = prefersReduced ? value : display

  const formatted = React.useMemo(() => {
    const factor = Math.pow(10, decimals)
    const rounded = Math.round(shown * factor) / factor
    return rounded.toLocaleString(undefined, {
      minimumFractionDigits: decimals,
      maximumFractionDigits: decimals,
    })
  }, [shown, decimals])

  return (
    <span className={cn('tabular-nums', className)}>
      {prefix}
      {formatted}
      {suffix}
    </span>
  )
}
