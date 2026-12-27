export interface SessionStatus {
  auth_required: boolean
  authenticated: boolean
  role: string | null
}

export type PageId =
  | 'overview'
  | 'campaign'
  | 'allocation'
  | 'creative'
  | 'experiments'
  | 'explanation'

export interface CampaignSummary {
  campaign_id: string
  title: string
  request_count: number
  total_budget_usd: number
  latest_as_of: string
  objectives: string[]
  secondary_metrics: string[]
  ad_count: number
  sample_case_id: string | null
}

export interface RunSummary {
  run_id: string
  case_id: string
  campaign_id: string
  as_of: string
  budget_usd: number
  allocated_usd: number
  unallocated_budget_usd: number
  approval_state: string
  review_required: boolean
  optimization_status: string
  created_at: string
}

export interface OverviewResponse {
  total_campaigns: number
  total_scored_requests: number
  baseline_output_rows: number
  total_available_budget_usd: number
  baseline_recommended_allocation_usd: number
  baseline_unallocated_budget_usd: number
  runs_requiring_review: number
  recent_runs: RunSummary[]
}

export interface CampaignDetail {
  campaign_id: string
  title: string
  brief_markdown: string
  ads: Array<Record<string, unknown>>
  requests: Array<Record<string, string>>
  eligible_markets: string[]
  recent_runs: RunSummary[]
}

export interface AllocationItem {
  ad_variant_id: string
  scope: { scope_id: string }
  allocation_usd: number
}

export interface DecisionMetric {
  ad_variant_id: string
  scope: { scope_id: string }
  spend_usd: number
  qualifying_outcomes: number | null
  primary: {
    name: string
    value: number | null
    unit: string
    status: string
  }
  secondary: {
    name: string
    value: number | null
    unit: string
    status: string
    operator: string
    limit: number
    meets_limit: boolean | null
    confidence_interval?: {
      lower_bound: number
      upper_bound: number
      point_estimate: number
      sample_size: number
    } | null
    bayesian_posterior?: {
      point_estimate: number
      lower_bound: number
      upper_bound: number
    } | null
    confidence_interval_passes_limit?: boolean | null
  }
  confidence?: {
    confidence_category: string
    needs_more_evidence: boolean
    recommended_action: string
    cost_per_outcome_interval?: {
      point_estimate: number | null
      lower_bound: number | null
      upper_bound: number | null
    } | null
  }
}

export interface AnalysisRunRecord {
  run_id: string
  case_id: string
  campaign_id: string
  as_of: string
  budget_usd: number
  allocated_usd: number
  unallocated_budget_usd: number
  approval_state: string
  review_required: boolean
  optimization_status: string
  request: Record<string, string>
  row: {
    case_id: string
    allocations: AllocationItem[]
    unallocated_budget_usd: number
    decision_metrics: DecisionMetric[]
    creative_recommendations: Array<Record<string, unknown>>
    comparisons: Array<Record<string, unknown>>
    evidence_refs: Array<{ source_id: string; detail: string }>
    rationale: string
  }
  scope_directory?: Record<
    string,
    {
      region?: string
      platform?: string
      placement?: string
      audience?: string
      eligible?: boolean
      max_spend_usd?: number | null
    }
  >
  trace: Record<string, unknown>
  creative: Array<Record<string, unknown>>
  explanation: {
    rationale: string
    selected: Array<Record<string, unknown>>
    rejected: Array<Record<string, unknown>>
    constraints_applied: string[]
    supporting_record_ids: string[]
  }
  audit: Record<string, unknown>
  approvals: Array<Record<string, unknown>>
  created_at: string
}

export interface AnalysisRunPayload {
  case_id?: string
  campaign_id?: string
  budget_usd?: number
  as_of?: string
  question?: string
  require_secondary_interval_pass: boolean
}
