import type {
  AnalysisRunPayload,
  AnalysisRunRecord,
  CampaignDetail,
  CampaignSummary,
  OverviewResponse,
} from '../types'

const API_BASE = import.meta.env.VITE_API_BASE || ''

async function apiRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const apiKey = window.localStorage.getItem('campaign_api_key')
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    ...(init?.headers as Record<string, string> | undefined),
  }
  if (apiKey) {
    headers['X-API-Key'] = apiKey
  }

  const response = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers,
  })
  if (!response.ok) {
    let detail = `HTTP ${response.status}`
    try {
      const body = await response.json()
      if (body?.detail) {
        detail = typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail)
      }
    } catch {
      // ignore non-JSON error payload
    }
    throw new Error(detail)
  }
  return (await response.json()) as T
}

export const api = {
  getOverview: () => apiRequest<OverviewResponse>('/api/overview'),
  listCampaigns: () => apiRequest<{ campaigns: CampaignSummary[] }>('/api/campaigns'),
  getCampaign: (campaignId: string) =>
    apiRequest<CampaignDetail>(`/api/campaigns/${encodeURIComponent(campaignId)}`),
  runAnalysis: (payload: AnalysisRunPayload) =>
    apiRequest<AnalysisRunRecord>('/api/analysis/run', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  getAnalysis: (runId: string) =>
    apiRequest<AnalysisRunRecord>(`/api/analysis/${encodeURIComponent(runId)}`),
  submitApproval: (payload: {
    run_id: string
    decision: 'APPROVED' | 'REJECTED' | 'NEEDS_REVISION'
    reviewer: string
    notes: string
  }) =>
    apiRequest<{
      approval_id: string
      run_id: string
      state: string
      auto_spend_executed: boolean
      message: string
    }>('/api/approvals', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
}
