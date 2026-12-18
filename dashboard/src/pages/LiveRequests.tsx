import * as React from 'react'
import { Link } from 'react-router-dom'
import {
  ChevronLeft,
  ChevronRight,
  Eye,
  Pause,
  Play,
  Plus,
  Search,
  Wifi,
} from 'lucide-react'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import {
  PrivacyBadge,
  ProfileBadge,
  StatusBadge,
  TierBadge,
} from '@/components/dashboard/StatusBadges'
import {
  fetchRequests,
  generateSimulatedLiveRequest,
  IS_LIVE_API_CONFIGURED,
} from '@/lib/api'
import type { RequestRecordItem } from '@/types/routellm'

export default function LiveRequests() {
  const [requests, setRequests] = React.useState<RequestRecordItem[]>([])
  const [streaming, setStreaming] = React.useState(true)
  const [search, setSearch] = React.useState('')
  const [statusFilter, setStatusFilter] = React.useState<string>('all')
  const [tierFilter, setTierFilter] = React.useState<string>('all')
  const [modelFilter, setModelFilter] = React.useState<string>('all')
  const [page, setPage] = React.useState(1)
  const [pageSize, setPageSize] = React.useState(10)
  const [previewReq, setPreviewReq] = React.useState<RequestRecordItem | null>(null)

  React.useEffect(() => {
    fetchRequests().then(setRequests)
  }, [])

  React.useEffect(() => {
    if (!streaming) return
    if (IS_LIVE_API_CONFIGURED) {
      const timer = window.setInterval(() => {
        fetchRequests().then(setRequests)
      }, 3000)
      return () => window.clearInterval(timer)
    }
    const timer = window.setInterval(() => {
      const next = generateSimulatedLiveRequest()
      setRequests((prev) => [next, ...prev.slice(0, 79)])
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
        const hay = `${r.id} ${r.intent} ${r.task_class} ${r.final_model_id ?? ''} ${r.provider} ${r.tenant_id}`.toLowerCase()
        if (!hay.includes(q)) return false
      }
      return true
    })
  }, [requests, search, statusFilter, tierFilter, modelFilter])

  const totalPages = Math.max(1, Math.ceil(filtered.length / pageSize))
  const safePage = Math.min(page, totalPages)
  const pagedRows = React.useMemo(() => {
    const start = (safePage - 1) * pageSize
    return filtered.slice(start, start + pageSize)
  }, [filtered, safePage, pageSize])

  const handleEmitOne = () => {
    const next = generateSimulatedLiveRequest()
    setRequests((prev) => [next, ...prev.slice(0, 79)])
  }

  return (
    <div className="space-y-4">
      <Card>
        <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <div className="flex flex-wrap items-center gap-2">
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
                {streaming
                  ? IS_LIVE_API_CONFIGURED
                    ? 'Live WS Feed'
                    : 'Simulated Feed'
                  : 'Paused'}
              </Badge>
              <Badge variant="secondary" className="font-mono text-[11px] tabular-nums">
                {filtered.length} matching
              </Badge>
            </div>
            <CardDescription>
              Inspect live routing decisions, token usage, latency, cost, and security blocks
            </CardDescription>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {!IS_LIVE_API_CONFIGURED && (
              <Button variant="outline" size="sm" onClick={handleEmitOne} className="gap-1.5">
                <Plus className="size-3.5" />
                Emit Sample Event
              </Button>
            )}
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
            <div className="relative">
              <Search className="pointer-events-none absolute top-2 left-2.5 size-4 text-muted-foreground" />
              <Input
                value={search}
                onChange={(e) => {
                  setSearch(e.target.value)
                  setPage(1)
                }}
                placeholder="Search ID, model, provider..."
                className="pl-8"
              />
            </div>

            <Select
              value={statusFilter}
              onValueChange={(v) => {
                setStatusFilter(v ?? 'all')
                setPage(1)
              }}
            >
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

            <Select
              value={tierFilter}
              onValueChange={(v) => {
                setTierFilter(v ?? 'all')
                setPage(1)
              }}
            >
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

            <Select
              value={modelFilter}
              onValueChange={(v) => {
                setModelFilter(v ?? 'all')
                setPage(1)
              }}
            >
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

          <div className="rounded-lg border">
            <Table>
              <TableHeader className="bg-muted/40">
                <TableRow>
                  <TableHead>Request ID</TableHead>
                  <TableHead>Timestamp</TableHead>
                  <TableHead>Model / Provider</TableHead>
                  <TableHead className="text-right">Latency</TableHead>
                  <TableHead className="text-right">Token Usage</TableHead>
                  <TableHead className="text-right">Cost</TableHead>
                  <TableHead>Status</TableHead>
                  <TableHead className="text-right">Details</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {pagedRows.length === 0 ? (
                  <TableRow>
                    <TableCell colSpan={8} className="py-10 text-center text-muted-foreground">
                      No requests match the active filters.
                    </TableCell>
                  </TableRow>
                ) : (
                  pagedRows.map((req) => (
                    <TableRow key={req.id}>
                      <TableCell>
                        <Link
                          to={`/requests/${req.id}`}
                          className="font-mono font-semibold text-primary hover:underline"
                        >
                          {req.id}
                        </Link>
                        <div className="mt-0.5 flex items-center gap-1.5 text-[11px] text-muted-foreground">
                          <span>{req.tenant_id}</span>
                          <span>&middot;</span>
                          <ProfileBadge profile={req.profile} />
                        </div>
                      </TableCell>
                      <TableCell className="font-mono text-xs text-muted-foreground tabular-nums">
                        {new Date(req.created_at).toLocaleTimeString()}
                      </TableCell>
                      <TableCell>
                        <div className="flex items-center gap-1.5">
                          <span className="font-mono font-medium">
                            {req.final_model_id ?? req.error_code ?? 'blocked'}
                          </span>
                          <TierBadge tier={req.tier} />
                        </div>
                        <div className="mt-0.5 flex items-center gap-1.5 text-[11px] text-muted-foreground">
                          <span className="font-mono">{req.provider}</span>
                          <PrivacyBadge privacy={req.privacy_class} />
                          {req.cache_hit && (
                            <Badge
                              variant="outline"
                              className="h-4 border-emerald-500/30 px-1 text-[10px] text-emerald-600 dark:text-emerald-400"
                            >
                              CACHE
                            </Badge>
                          )}
                        </div>
                      </TableCell>
                      <TableCell className="text-right font-mono tabular-nums">
                        {req.latency_ms} ms
                      </TableCell>
                      <TableCell className="text-right font-mono tabular-nums">
                        <div>
                          {(req.input_tokens + req.output_tokens).toLocaleString()} tok
                        </div>
                        <div className="text-[11px] text-muted-foreground">
                          {req.input_tokens} in / {req.output_tokens} out
                        </div>
                      </TableCell>
                      <TableCell className="text-right font-mono tabular-nums">
                        <div>${req.cost_usd.toFixed(6)}</div>
                        <div className="text-[11px] text-emerald-600 dark:text-emerald-400">
                          -${req.savings_usd.toFixed(5)}
                        </div>
                      </TableCell>
                      <TableCell>
                        <StatusBadge status={req.status} />
                      </TableCell>
                      <TableCell className="text-right">
                        <div className="flex items-center justify-end gap-1">
                          <Button
                            variant="ghost"
                            size="icon-xs"
                            onClick={() => setPreviewReq(req)}
                            title="Quick preview"
                            aria-label={`Quick preview ${req.id}`}
                          >
                            <Eye className="size-3.5" />
                          </Button>
                          <Link to={`/requests/${req.id}`}>
                            <Button variant="outline" size="xs">
                              View Details
                            </Button>
                          </Link>
                        </div>
                      </TableCell>
                    </TableRow>
                  ))
                )}
              </TableBody>
            </Table>
          </div>

          <div className="flex flex-col items-center justify-between gap-3 text-xs text-muted-foreground sm:flex-row">
            <div className="flex items-center gap-2">
              <span>Rows per page</span>
              <Select
                value={String(pageSize)}
                onValueChange={(v) => {
                  setPageSize(Number(v) || 10)
                  setPage(1)
                }}
              >
                <SelectTrigger size="sm" className="w-20">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="5">5</SelectItem>
                  <SelectItem value="10">10</SelectItem>
                  <SelectItem value="25">25</SelectItem>
                </SelectContent>
              </Select>
            </div>

            <div className="flex items-center gap-2 tabular-nums">
              <span>
                Page {safePage} of {totalPages}
              </span>
              <Button
                variant="outline"
                size="icon-sm"
                disabled={safePage <= 1}
                onClick={() => setPage((p) => Math.max(1, p - 1))}
                aria-label="Previous page"
              >
                <ChevronLeft className="size-4" />
              </Button>
              <Button
                variant="outline"
                size="icon-sm"
                disabled={safePage >= totalPages}
                onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                aria-label="Next page"
              >
                <ChevronRight className="size-4" />
              </Button>
            </div>
          </div>
        </CardContent>
      </Card>

      <Dialog open={previewReq !== null} onOpenChange={(open) => !open && setPreviewReq(null)}>
        <DialogContent className="sm:max-w-lg">
          {previewReq && (
            <>
              <DialogHeader>
                <DialogTitle className="flex items-center gap-2 font-mono text-sm">
                  {previewReq.id}
                  <StatusBadge status={previewReq.status} />
                </DialogTitle>
                <DialogDescription>
                  {previewReq.task_class} &middot; {previewReq.final_model_id ?? 'blocked'} (
                  {previewReq.provider}) &middot; {previewReq.latency_ms} ms
                </DialogDescription>
              </DialogHeader>

              <div className="space-y-3 text-xs">
                <div>
                  <p className="mb-1 font-medium text-muted-foreground">Prompt Preview</p>
                  <pre className="whitespace-pre-wrap rounded-md border bg-muted/40 p-2.5 font-mono">
                    {previewReq.prompt_preview}
                  </pre>
                </div>
                <div>
                  <p className="mb-1 font-medium text-muted-foreground">Response Output (Escaped)</p>
                  <pre className="whitespace-pre-wrap rounded-md border bg-muted/40 p-2.5 font-mono">
                    {previewReq.response_preview}
                  </pre>
                </div>
              </div>

              <DialogFooter>
                <Link to={`/requests/${previewReq.id}`}>
                  <Button size="sm">Open Full Decision Trace</Button>
                </Link>
              </DialogFooter>
            </>
          )}
        </DialogContent>
      </Dialog>
    </div>
  )
}
