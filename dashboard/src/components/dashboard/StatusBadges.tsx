import { Badge } from '@/components/ui/badge'
import type {
  BreakerState,
  PolicyProfile,
  PrivacyClass,
  RequestStatus,
  Tier,
} from '@/types/routellm'
import { cn } from 'cn'

export function StatusBadge({ status }: { status: RequestStatus }) {
  const styles: Record<RequestStatus, string> = {
    ok: 'border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300',
    blocked: 'border-rose-500/30 bg-rose-500/10 text-rose-700 dark:text-rose-300',
    error: 'border-rose-500/30 bg-rose-500/10 text-rose-700 dark:text-rose-300',
    degraded: 'border-amber-500/30 bg-amber-500/10 text-amber-700 dark:text-amber-300',
  }
  return (
    <Badge variant="outline" className={cn('uppercase text-[10px] font-semibold', styles[status])}>
      {status}
    </Badge>
  )
}

export function TierBadge({ tier }: { tier: Tier | null }) {
  if (!tier) {
    return (
      <Badge variant="outline" className="text-[10px] text-muted-foreground">
        N/A
      </Badge>
    )
  }
  const styles: Record<Tier, string> = {
    S: 'border-sky-500/30 bg-sky-500/10 text-sky-700 dark:text-sky-300',
    M: 'border-violet-500/30 bg-violet-500/10 text-violet-700 dark:text-violet-300',
    L: 'border-amber-500/30 bg-amber-500/10 text-amber-700 dark:text-amber-300',
  }
  return (
    <Badge variant="outline" className={cn('font-mono text-[10px] font-semibold', styles[tier])}>
      Tier {tier}
    </Badge>
  )
}

export function BreakerBadge({ state }: { state: BreakerState }) {
  const styles: Record<BreakerState, string> = {
    closed: 'border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300',
    half_open: 'border-amber-500/30 bg-amber-500/10 text-amber-700 dark:text-amber-300',
    open: 'border-rose-500/30 bg-rose-500/10 text-rose-700 dark:text-rose-300',
  }
  const labels: Record<BreakerState, string> = {
    closed: 'CLOSED',
    half_open: 'HALF-OPEN',
    open: 'OPEN',
  }
  return (
    <Badge variant="outline" className={cn('text-[10px] font-semibold', styles[state])}>
      {labels[state]}
    </Badge>
  )
}

export function PrivacyBadge({ privacy }: { privacy: PrivacyClass }) {
  const styles: Record<PrivacyClass, string> = {
    PUBLIC: 'border-border bg-muted/60 text-muted-foreground',
    INTERNAL: 'border-blue-500/30 bg-blue-500/10 text-blue-700 dark:text-blue-300',
    SENSITIVE: 'border-amber-500/30 bg-amber-500/10 text-amber-700 dark:text-amber-300',
    RESTRICTED: 'border-rose-500/30 bg-rose-500/10 text-rose-700 dark:text-rose-300',
  }
  return (
    <Badge variant="outline" className={cn('font-mono text-[10px]', styles[privacy])}>
      {privacy}
    </Badge>
  )
}

export function ProfileBadge({ profile }: { profile: PolicyProfile }) {
  return (
    <Badge variant="secondary" className="capitalize text-[11px]">
      {profile}
    </Badge>
  )
}
