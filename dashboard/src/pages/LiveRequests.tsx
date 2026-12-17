import * as React from 'react'
import { Link } from 'react-router-dom'
import { Pause, Play, Plus, Search, Wifi } from 'lucide-react'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import {
  PrivacyBadge,
  ProfileBadge,
  StatusBadge,
  TierBadge,
} from '@/components/dashboard/StatusBadges'
import { fetchRequests, generateSimulatedLiveRequest } from '@/lib/api'
import type { RequestRecordItem } from '@/types/routellm'

export default function LiveRequests() {
  const [requests, setRequests] = React.useState<RequestRecordItem[]>([])
  const [streaming, setStreaming] = React.useState(true)
  const [search, setSearch] = React.useState('')
  const [statusFilter, setStatusFilter] = React.useState<string>('all')
  const [tierFilter, setTierFilter] = React.useState<string>('all')
  const [modelFilter, setModelFilter] = React.useState<string>('all')

  React.useEffect(() => {
    fetchRequests().then(setRequests)
  }, [])

  React.useEffect(() => {
    if (!streaming) return
    const timer = window.setInterval(() => {
      const next = generateSimulatedLiveRequest()
      setRequests((prev) => [next, ...prev.slice(0, 49)])
    }, 3500)
    return () => window.clearInterval(timer)
  }, [streaming])

  const uniqueModels = React.useMemo(() => {
    const set = new Set<string>()
    for (const r of requests) {
      if (r.final_model_id) set.add(r.final_model_id)
    }
    return Array.from(set).sort()
  }, [requests])

  const filtered = React.useMemo(() => {
    const q = search.trim().toLowerCase()
    return requests.filter((r) => {
      if (statusFilter !== 'all' && r.status !== statusFilter) return false
      if (tierFilter !== 'all' && r.tier !== tierFilter) return false
      if (modelFilter !== 'all' && r.final_model_id !== modelFilter) return false
      if (q) {
        const hay = `${r.id} ${r.intent} ${r.task_class} ${r.final_model_id ?? ''} ${r.tenant_id}`.toLowerCase()
        if (!hay.includes(q)) return false
      }
      return true
    })
  }, [requests, search, statusFilter, tierFilter, modelFilter])

  const handleEmitOne = () => {
    const next = generateSimulatedLiveRequest()
    setRequests((prev) => [next, ...prev.slice(0, 49)])
  }

  return (
    <div className="space-y-4">
      <Card>
        <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <div className="flex items-center gap-2">
              <CardTitle>Gateway Request Stream</CardTitle>
              <Badge
                variant="outline"
                className={
                  streaming
                    ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300'
                    : 'text-muted-foreground'
                }
              >
                <Wifi className="mr-1 size-3" />
                {streaming ? 'Live WS Feed' : 'Paused'}
              </Badge>
            </div>
            <CardDescription>
              Inspect live routing decisions, cache hits, fallback hops, and security blocks
            </CardDescription>
          </div>
          <div className="flex items-center gap-2">
            <Button variant="outline" size="sm" onClick={handleEmitOne} className="gap-1.5">
              <Plus className="size-3.5" />
              Simulate Event
            </Button>
            <Button
              variant={streaming ? 'secondary' : 'default'}
              size="sm"
              onClick={() => setStreaming((s) => !s)}
              className="gap-1.5"
            >
              {streaming ? (
                <>
                  <Pause className="size-3.5" />
                  Pause Stream
                </>
              ) : (
                <>
                  <Play className="size-3.5" />
                  Resume Stream
                </>
              )}
            </Button>
          </div>
        </CardHeader>

        <CardContent className="space-y-4">
          <div className="grid gap-3 md:grid-cols-4">
            <div className="relative md:col-span-1">
              <Search className="pointer-events-none absolute top-2 left-2.5 size-4 text-muted-foreground" />
              <Input
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="Search ID, task, intent..."
                className="pl-8"
              />
            </div>

            <Select value={statusFilter} onValueChange={(v) => setStatusFilter(v ?? 'all')}>
              <SelectTrigger className="w-full">
                <SelectValue placeholder="Filter status" />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">All Statuses</SelectItem>
                <SelectItem value="ok">OK</SelectItem>
                <SelectItem value="degraded">Degraded</SelectItem>
                <SelectItem value="blocked">Blocked</SelectItem>
                <SelectItem value="error">Error</SelectItem>
              </SelectContent>
            </Select>

            <Select value={tierFilter} onValueChange={(v) => setTierFilter(v ?? 'all')}>
              <SelectTrigger className="w-full">
                <SelectValue placeholder="Filter tier" />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">All Tiers</SelectItem>
                <SelectItem value="S">Tier S (Small / Local)</SelectItem>
                <SelectItem value="M">Tier M (Medium)</SelectItem>
                <SelectItem value="L">Tier L (Large)</SelectItem>
              </SelectContent>
            </Select>

            <Select value={modelFilter} onValueChange={(v) => setModelFilter(v ?? 'all')}>
              <SelectTrigger className="w-full">
                <SelectValue placeholder="Filter model" />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">All Models</SelectItem>
                {uniqueModels.map((m) => (
                  <SelectItem key={m} value={m}>
                    {m}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          <div className="overflow-x-auto rounded-lg border">
            <table className="w-full text-xs">
              <thead>
                <tr className="border-b bg-muted/40 text-left text-muted-foreground">
                  <th className="px-3 py-2.5 font-medium">Request ID</th>
                  <th className="px-3 py-2.5 font-medium">Task / Privacy</th>
                  <th className="px-3 py-2.5 font-medium">Profile</th>
                  <th className="px-3 py-2.5 font-medium">Chosen Model</th>
                  <th className="px-3 py-2.5 font-medium">Status</th>
                  <th className="px-3 py-2.5 font-medium text-right">Hops</th>
                  <th className="px-3 py-2.5 font-medium text-right">Latency</th>
                  <th className="px-3 py-2.5 font-medium text-right">Cost / Saved</th>
                </tr>
              </thead>
              <tbody>
                {filtered.length === 0 ? (
                  <tr>
                    <td colSpan={8} className="px-3 py-8 text-center text-muted-foreground">
                      No requests match the active filters.
                    </td>
                  </tr>
                ) : (
                  filtered.map((req) => (
                    <tr key={req.id} className="border-b last:border-0 hover:bg-muted/30">
                      <td className="px-3 py-2.5 align-top">
                        <Link
                          to={`/requests/${req.id}`}
                          className="font-mono font-semibold text-primary hover:underline"
                        >
                          {req.id}
                        </Link>
                        <p className="mt-0.5 text-[11px] text-muted-foreground">
                          {req.tenant_id} &middot; {new Date(req.created_at).toLocaleTimeString()}
                        </p>
                      </td>
                      <td className="px-3 py-2.5 align-top">
                        <div className="flex items-center gap-1.5">
                          <span className="font-mono font-medium">{req.task_class}</span>
                          <PrivacyBadge privacy={req.privacy_class} />
                        </div>
                        <p className="mt-0.5 max-w-[230px] truncate text-[11px] text-muted-foreground">
                          {req.intent}
                        </p>
                      </td>
                      <td className="px-3 py-2.5 align-top">
                        <ProfileBadge profile={req.profile} />
                      </td>
                      <td className="px-3 py-2.5 align-top">
                        <div className="flex items-center gap-1.5">
                          <span className="font-mono font-medium">
                            {req.final_model_id ?? req.error_code ?? 'blocked'}
                          </span>
                          <TierBadge tier={req.tier} />
                        </div>
                        {req.cache_hit && (
                          <Badge
                            variant="outline"
                            className="mt-1 border-emerald-500/30 text-[10px] text-emerald-600 dark:text-emerald-400"
                          >
                            CACHE HIT
                          </Badge>
                        )}
                      </td>
                      <td className="px-3 py-2.5 align-top">
                        <StatusBadge status={req.status} />
                      </td>
                      <td className="px-3 py-2.5 text-right align-top font-mono tabular-nums">
                        {req.hops}
                      </td>
                      <td className="px-3 py-2.5 text-right align-top font-mono tabular-nums">
                        {req.latency_ms} ms
                      </td>
                      <td className="px-3 py-2.5 text-right align-top font-mono tabular-nums">
                        <div>${req.cost_usd.toFixed(6)}</div>
                        <div className="text-[11px] text-emerald-600 dark:text-emerald-400">
                          -${req.savings_usd.toFixed(5)}
                        </div>
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </CardContent>
      </Card>
    </div>
  )
}
