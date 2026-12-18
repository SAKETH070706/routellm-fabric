import * as React from 'react'
import { Button } from '@/components/ui/button'
import { cn } from 'cn'

interface SpotlightCardProps extends React.ComponentProps<'div'> {
  spotlightColor?: string
}

/**
 * Pointer spotlight container updating CSS custom properties directly on DOM
 * to avoid React state re-renders on mousemove.
 */
export function SpotlightCard({
  className,
  spotlightColor = 'rgba(37, 99, 235, 0.12)',
  children,
  onMouseMove,
  onMouseLeave,
  ...props
}: SpotlightCardProps) {
  const overlayRef = React.useRef<HTMLDivElement>(null)

  const handleMouseMove = (e: React.MouseEvent<HTMLDivElement>) => {
    const overlay = overlayRef.current
    if (overlay) {
      const rect = e.currentTarget.getBoundingClientRect()
      overlay.style.background = `radial-gradient(240px circle at ${e.clientX - rect.left}px ${e.clientY - rect.top}px, ${spotlightColor}, transparent 75%)`
      overlay.style.opacity = '1'
    }
    onMouseMove?.(e)
  }

  const handleMouseLeave = (e: React.MouseEvent<HTMLDivElement>) => {
    if (overlayRef.current) {
      overlayRef.current.style.opacity = '0'
    }
    onMouseLeave?.(e)
  }

  return (
    <div
      onMouseMove={handleMouseMove}
      onMouseLeave={handleMouseLeave}
      className={cn(
        'relative overflow-hidden rounded-xl transition-shadow duration-150 hover:shadow-sm',
        className
      )}
      {...props}
    >
      <div
        ref={overlayRef}
        aria-hidden="true"
        className="pointer-events-none absolute inset-0 opacity-0 transition-opacity duration-200"
      />
      <div className="relative z-10 h-full">{children}</div>
    </div>
  )
}

interface ShineBorderProps extends React.ComponentProps<'div'> {
  tone?: 'primary' | 'emerald' | 'amber' | 'rose'
}

export function ShineBorder({
  tone = 'primary',
  className,
  children,
  ...props
}: ShineBorderProps) {
  const gradients: Record<NonNullable<ShineBorderProps['tone']>, string> = {
    primary: 'from-blue-600/50 via-sky-400/30 to-blue-600/50',
    emerald: 'from-blue-500/45 via-sky-400/25 to-blue-500/45',
    amber: 'from-blue-600/45 via-blue-300/25 to-blue-600/45',
    rose: 'from-destructive/55 via-blue-500/25 to-destructive/55',
  }

  return (
    <div
      className={cn(
        'animate-shine-border relative rounded-xl bg-gradient-to-r p-[1px]',
        gradients[tone],
        className
      )}
      {...props}
    >
      <div className="h-full rounded-[calc(var(--radius-xl)-1px)] bg-card">{children}</div>
    </div>
  )
}

type ShimmerButtonProps = React.ComponentProps<typeof Button>

export function ShimmerButton({ className, children, ...props }: ShimmerButtonProps) {
  return (
    <Button
      className={cn('relative overflow-hidden transition-transform active:scale-[0.99]', className)}
      {...props}
    >
      <span
        aria-hidden="true"
        className="animate-shimmer-sweep pointer-events-none absolute inset-y-0 left-0 w-1/3 bg-gradient-to-r from-transparent via-white/25 to-transparent"
      />
      <span className="relative z-10 inline-flex items-center gap-1.5">{children}</span>
    </Button>
  )
}

export function PageTransition({
  routeKey,
  children,
}: {
  routeKey: string
  children: React.ReactNode
}) {
  return (
    <div key={routeKey} className="animate-page-enter">
      {children}
    </div>
  )
}
