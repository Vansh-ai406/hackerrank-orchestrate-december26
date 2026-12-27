import type {
  AnalysisRunPayload,
  AnalysisRunRecord,
  CampaignDetail,
  CampaignSummary,
  OverviewResponse,
  SessionStatus,
} from '../types'

const API_BASE = import.meta.env.VITE_API_BASE || ''

let unauthorizedHandler: (() => void) | null = null

export function setUnauthorizedHandler(handler: (() => void) | null): void {
  unauthorizedHandler = handler
}

function readCsrfCookie(): string | null {
  if (typeof document === 'undefined') return null
  for (const part of document.cookie.split(';')) {
    const [rawKey, ...rest] = part.trim().split('=')
    if (rawKey === 'campaign_csrf') {
      return decodeURIComponent(rest.join('='))
    }
  }
  return null
}

async function apiRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const method = (init?.method || 'GET').toUpperCase()
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    ...(init?.headers as Record<string, string> | undefined),
  }
  if (!['GET', 'HEAD', 'OPTIONS'].includes(method)) {
    const csrfToken = readCsrfCookie()
    if (csrfToken) {
      headers['X-CSRF-Token'] = csrfToken
    }
  }

  const response = await fetch(`${API_BASE}${path}`, {
    ...init,
    credentials: 'include',
    headers,
  })
  if (response.status === 401 && unauthorizedHandler && path !== '/api/auth/session' && path !== '/api/auth/login') {
    unauthorizedHandler()
  }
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
  getSession: () => apiRequest<SessionStatus>('/api/auth/session'),
  login: (apiKey: string) =>
    apiRequest<SessionStatus>('/api/auth/login', {
      method: 'POST',
      body: JSON.stringify({ api_key: apiKey }),
    }),
  logout: () =>
    apiRequest<SessionStatus>('/api/auth/logout', {
      method: 'POST',
    }),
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
