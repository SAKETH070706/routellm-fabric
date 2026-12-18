export type PolicyProfile = 'economy' | 'balanced' | 'quality' | 'realtime'

export type TaskClass =
  | 'qa_simple'
  | 'summarize'
  | 'extract'
  | 'classify'
  | 'rewrite'
  | 'code'
  | 'math'
  | 'reasoning'
  | 'planning_design'
  | 'chat'
  | 'other'

export type PrivacyClass = 'PUBLIC' | 'INTERNAL' | 'SENSITIVE' | 'RESTRICTED'

export type RequestStatus = 'ok' | 'blocked' | 'error' | 'degraded'

export type Tier = 'S' | 'M' | 'L'

export type Locality = 'external' | 'local'

export type BreakerState = 'closed' | 'half_open' | 'open'

export type UserRole = 'admin' | 'viewer'

export interface AuthUser {
  email: string
  name: string
  role: UserRole
  tenantId: string
  token: string
}

export interface CandidateScore {
  model_id: string
  q_hat: number
  cost_est: number
  cost_worst: number
  latency_est_ms: number
  utility: number
}

export interface RejectionReason {
  model_id: string
  code: string
  detail: string
}

export interface RouteDecision {
  decision_id: string
  request_id: string
  ranked: CandidateScore[]
  rejected: RejectionReason[]
  chosen_model_id: string | null
  below_floor: boolean
  relaxed: string[]
  explore: boolean
  router_version: string
  policy_version: string
  error?: string | null
}

export interface ModelCallTrace {
  hop: number
  model_id: string
  started_at: string
  latency_ms: number
  ttft_ms: number | null
  input_tokens: number
  output_tokens: number
  cost_usd: number
  finish_reason: string
  error_code: string | null
  gate_accept: boolean
  gate_reasons: string[]
}

export interface EvaluationTrace {
  id: number
  model_id: string
  method: 'objective' | 'judge' | 'human'
  score: number
  accepted: boolean
  hallucination_flag: boolean
  judge_model_id: string | null
  judge_cost_usd: number
  created_at: string
}

export interface AnalysisSummary {
  difficulty: number
  task_class: TaskClass
  intent: string
  privacy: PrivacyClass
  est_input_tokens: number
  est_output_tokens: number
  has_code: boolean
  has_math: boolean
  needs_tools: string[]
  pii_redacted_count: number
  analyzer_version: string
}

export interface RequestRecordItem {
  id: string
  tenant_id: string
  created_at: string
  profile: PolicyProfile
  task_class: TaskClass
  intent: string
  difficulty: number
  privacy_class: PrivacyClass
  est_input_tokens: number
  input_tokens: number
  output_tokens: number
  provider: string
  status: RequestStatus
  error_code: string | null
  final_model_id: string | null
  tier: Tier | null
  hops: number
  cache_hit: boolean
  cost_usd: number
  baseline_cost_usd: number
  savings_usd: number
  overhead_cost_usd: number
  latency_ms: number
  router_overhead_ms: number
  flags: string[]
  tools_used: string[]
  prompt_preview: string
  response_preview: string
}

export interface RequestDetail extends RequestRecordItem {
  analysis: AnalysisSummary
  decision: RouteDecision
  calls: ModelCallTrace[]
  evaluations: EvaluationTrace[]
}

export interface ActiveAlert {
  id: string
  severity: 'critical' | 'warning' | 'info'
  title: string
  detail: string
  timestamp: string
  source: string
}

export interface OverviewStats {
  total_requests: number
  total_tokens_24h: number
  total_spend_usd: number
  baseline_spend_usd: number
  cost_saved_usd: number
  savings_pct: number
  avg_quality: number
  success_rate_pct: number
  avg_latency_ms: number
  p95_latency_ms: number
  fallback_rate_pct: number
  cache_hit_rate_pct: number
  block_rate_pct: number
  active_alerts: ActiveAlert[]
}

export interface TimeseriesPoint {
  time: string
  actual_cost: number
  always_large_cost: number
  requests: number
  tier_s: number
  tier_m: number
  tier_l: number
  tier_local: number
  avg_latency_ms: number
  p95_latency_ms: number
}

export interface ModelHealthItem {
  id: string
  provider: string
  vendor_model: string
  tier: Tier
  locality: Locality
  enabled: boolean
  breaker_state: BreakerState
  error_rate_pct: number
  consecutive_failures: number
  p50_latency_ms: number
  p95_latency_ms: number
  avg_quality: number
  calls_24h: number
  price_in_per_mtok: number
  price_out_per_mtok: number
  ctx_window: number
}

export interface CapabilityCell {
  model_id: string
  task_class: TaskClass
  bucket: 'low' | 'mid' | 'high'
  q_hat: number
  alpha: number
  beta: number
  n_obs: number
  degraded: boolean
}

export interface DriftEvent {
  id: string
  model_id: string
  task_class: TaskClass
  detected_at: string
  slow_ewma: number
  fast_ewma: number
  delta: number
  status: 'active' | 'resolved'
  action_taken: string
}

export interface BreakerTimelineEvent {
  id: string
  model_id: string
  timestamp: string
  from_state: BreakerState
  to_state: BreakerState
  reason: string
}

export interface BenchmarkSystemRow {
  system: string
  is_ours?: boolean
  avg_quality: number
  total_cost_usd: number
  cost_savings_pct: number
  p50_latency_ms: number
  p95_latency_ms: number
  fallback_rate_pct: number
  hallucination_rate_pct: number
}

export interface BenchmarkCategoryRow {
  category: TaskClass
  count: number
  routellm_quality: number
  always_large_quality: number
  routellm_cost_usd: number
  always_large_cost_usd: number
  savings_pct: number
  dominant_tier: Tier
}

export interface BenchmarkReport {
  id: string
  name: string
  created_at: string
  dataset_size: number
  judge_human_agreement_pct: number
  systems: BenchmarkSystemRow[]
  categories: BenchmarkCategoryRow[]
}

export interface SecurityBlockBreakdown {
  reason: string
  code: string
  count: number
  severity: 'high' | 'medium' | 'low'
}

export interface TenantBudgetStatus {
  tenant_id: string
  name: string
  daily_budget_usd: number
  spent_today_usd: number
  per_request_cap_usd: number
  rpm_limit: number
  current_rpm: number
  privacy_policy: 'redact_then_external' | 'local_only'
  rate_limit_events_24h: number
}

export interface RateLimitEvent {
  id: string
  timestamp: string
  tenant_id: string
  limit_type: 'RPM' | 'TPM' | 'CONCURRENCY' | 'BUDGET_CAP'
  action: 'throttled_429' | 'budget_blocked_402'
  request_id: string
}

export interface LedgerVerificationResult {
  verified: boolean
  checked_entries: number
  first_hash: string
  head_hash: string
  broken_at_id: string | null
  verified_at: string
  duration_ms: number
}

export interface SecuritySummary {
  total_screened: number
  total_blocked: number
  pii_redactions_24h: number
  redteam_asr_before_pct: number
  redteam_asr_after_pct: number
  blocks_by_reason: SecurityBlockBreakdown[]
  tenants: TenantBudgetStatus[]
  rate_limit_events: RateLimitEvent[]
}

export interface PlaygroundExplainResponse {
  request_id: string
  answer: string
  meta: {
    decision_id: string
    model_id: string
    tier: Tier
    cost_usd: number
    baseline_cost_usd: number
    savings_usd: number
    latency_ms: number
    hops: number
    cache_hit: boolean
    flags: string[]
    tools_used: string[]
  }
  analysis: AnalysisSummary
  decision: RouteDecision
}

export interface KnowledgeDocument {
  source_id: string
  char_count: number
  chunk_count: number
  uploaded: boolean
}
