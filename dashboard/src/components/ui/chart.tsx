import * as React from 'react'
import { ResponsiveContainer } from 'recharts'
import { cn } from 'cn'

export type ChartConfig = Record<
  string,
  {
    label: string
    color: string
  }
>

interface ChartContainerProps extends React.ComponentProps<'div'> {
  config?: ChartConfig
  heightClassName?: string
  children: React.ReactElement
}

export function ChartContainer({
  config,
  heightClassName = 'h-[280px]',
  className,
  style,
  children,
  ...props
}: ChartContainerProps) {
  const cssVars = React.useMemo(() => {
    const vars: Record<string, string> = {}
    if (config) {
      for (const [key, item] of Object.entries(config)) {
        vars[`--color-${key}`] = item.color
      }
    }
    return vars
  }, [config])

  return (
    <div
      data-slot="chart"
      className={cn('w-full text-xs', heightClassName, className)}
      style={{ ...cssVars, ...style } as React.CSSProperties}
      {...props}
    >
      <ResponsiveContainer width="100%" height="100%">
        {children}
      </ResponsiveContainer>
    </div>
  )
}

export const CHART_TOOLTIP_STYLE: React.CSSProperties = {
  backgroundColor: 'var(--popover)',
  color: 'var(--popover-foreground)',
  borderColor: 'var(--border)',
  borderRadius: '0.5rem',
  fontSize: '12px',
  boxShadow: '0 8px 24px -6px rgb(0 0 0 / 0.14)',
}
