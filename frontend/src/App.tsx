import { Suspense, lazy, useCallback, useEffect, useState } from 'react'
import { Layout } from './components/Layout'
import { useAsync } from './hooks/useAsync'
import { api, setUnauthorizedHandler } from './services/api'
import type { AnalysisRunPayload, AnalysisRunRecord, PageId, SessionStatus } from './types'

const OverviewPage = lazy(() =>
  import('./pages/OverviewPage').then((m) => ({ default: m.OverviewPage })),
)
const CampaignDetailsPage = lazy(() =>
  import('./pages/CampaignDetailsPage').then((m) => ({ default: m.CampaignDetailsPage })),
)
const BudgetAllocationPage = lazy(() =>
  import('./pages/BudgetAllocationPage').then((m) => ({ default: m.BudgetAllocationPage })),
)
const CreativeIntelligencePage = lazy(() =>
  import('./pages/CreativeIntelligencePage').then((m) => ({
    default: m.CreativeIntelligencePage,
  })),
)
const ExperimentationPage = lazy(() =>
  import('./pages/ExperimentationPage').then((m) => ({ default: m.ExperimentationPage })),
)
const DecisionExplanationPage = lazy(() =>
  import('./pages/DecisionExplanationPage').then((m) => ({
    default: m.DecisionExplanationPage,
  })),
)

export function App() {
  const [activePage, setActivePage] = useState<PageId>('overview')
  const [selectedCampaignId, setSelectedCampaignId] = useState<string>('campaign_01')
  const [activeRun, setActiveRun] = useState<AnalysisRunRecord | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [submitError, setSubmitError] = useState<string | null>(null)
  const [overviewActionError, setOverviewActionError] = useState<string | null>(null)

  const [session, setSession] = useState<SessionStatus | null>(null)
  const [sessionLoading, setSessionLoading] = useState(true)
  const [apiKeyInput, setApiKeyInput] = useState('')
  const [authError, setAuthError] = useState<string | null>(null)
  const [signingIn, setSigningIn] = useState(false)

  const loadSession = useCallback(async () => {
    setSessionLoading(true)
    try {
      const status = await api.getSession()
      setSession(status)
      setAuthError(null)
    } catch (err) {
      setSession({ auth_required: true, authenticated: false, role: null })
      setAuthError(err instanceof Error ? err.message : 'Unable to reach backend session check')
    } finally {
      setSessionLoading(false)
    }
  }, [])

  useEffect(() => {
    setUnauthorizedHandler(() => {
      setSession((prev) =>
        prev ? { ...prev, authenticated: false, role: null } : { auth_required: true, authenticated: false, role: null },
      )
    })
    void loadSession()
    return () => setUnauthorizedHandler(null)
  }, [loadSession])

  const dataEnabled = Boolean(session && (!session.auth_required || session.authenticated))

  const overviewState = useAsync(() => api.getOverview(), [dataEnabled], dataEnabled)
  const campaignsState = useAsync(() => api.listCampaigns(), [dataEnabled], dataEnabled)
  const campaignDetailState = useAsync(
    () => api.getCampaign(selectedCampaignId),
    [selectedCampaignId, dataEnabled],
    dataEnabled,
  )

  const campaigns = campaignsState.data?.campaigns || []

  const handleLogin = useCallback(
    async (event: React.FormEvent) => {
      event.preventDefault()
      if (!apiKeyInput.trim()) return
      setSigningIn(true)
      setAuthError(null)
      try {
        const status = await api.login(apiKeyInput.trim())
        setApiKeyInput('')
        setSession(status)
      } catch (err) {
        setAuthError(err instanceof Error ? err.message : 'Sign-in failed')
      } finally {
        setSigningIn(false)
      }
    },
    [apiKeyInput],
  )

  const handleLogout = useCallback(async () => {
    try {
      const status = await api.logout()
      setActiveRun(null)
      setSession(status)
    } catch {
      setSession({ auth_required: true, authenticated: false, role: null })
    }
  }, [])

  const handleRunAnalysis = useCallback(
    async (payload: AnalysisRunPayload) => {
      setSubmitting(true)
      setSubmitError(null)
      setOverviewActionError(null)
      try {
        const result = await api.runAnalysis(payload)
        setActiveRun(result)
        setActivePage('allocation')
        void overviewState.reload()
        void campaignDetailState.reload()
      } catch (err) {
        const message = err instanceof Error ? err.message : 'Failed to run analysis'
        setSubmitError(message)
        setOverviewActionError(message)
      } finally {
        setSubmitting(false)
      }
    },
    [overviewState, campaignDetailState],
  )

  const handleOpenRun = useCallback(async (runId: string) => {
    setOverviewActionError(null)
    try {
      const result = await api.getAnalysis(runId)
      setActiveRun(result)
      setActivePage('allocation')
    } catch (err) {
      setOverviewActionError(err instanceof Error ? err.message : 'Failed to open analysis run')
    }
  }, [])

  const handleSubmitApproval = useCallback(
    async (payload: {
      run_id: string
      decision: 'APPROVED' | 'REJECTED' | 'NEEDS_REVISION'
      reviewer: string
      notes: string
    }) => {
      await api.submitApproval(payload)
      const updated = await api.getAnalysis(payload.run_id)
      setActiveRun(updated)
      void overviewState.reload()
    },
    [overviewState],
  )

  const needsSignIn = Boolean(session?.auth_required && !session.authenticated)

  return (
    <Layout
      activePage={activePage}
      onNavigate={setActivePage}
      activeRun={activeRun}
      session={session}
      onLogout={handleLogout}
    >
      {sessionLoading ? (
        <div className="card" role="status" aria-live="polite">
          Verifying workspace session...
        </div>
      ) : needsSignIn ? (
        <section className="card" style={{ maxWidth: 520, margin: '2rem auto' }} aria-labelledby="auth-heading">
          <h2 id="auth-heading" style={{ marginTop: 0 }}>
            Workspace Sign-In Required
          </h2>
          <p style={{ color: 'var(--muted)', fontSize: '0.92rem' }}>
            Authentication is enforced on this deployment. Enter your assigned API access token to
            establish a secure HttpOnly session (required for portfolio data, analyses, media
            previews, and approvals).
          </p>
          {authError && (
            <div className="alert alert-error" role="alert">
              {authError}
            </div>
          )}
          <form onSubmit={(e) => void handleLogin(e)}>
            <label className="field" style={{ marginBottom: '1rem' }}>
              API Access Token
              <input
                type="password"
                autoComplete="current-password"
                value={apiKeyInput}
                onChange={(e) => setApiKeyInput(e.target.value)}
                placeholder="Paste your provisioned API token"
                required
              />
            </label>
            <div style={{ display: 'flex', gap: '0.75rem', alignItems: 'center' }}>
              <button type="submit" className="btn btn-primary" disabled={signingIn}>
                {signingIn ? 'Signing in...' : 'Sign In'}
              </button>
              <button type="button" className="btn" onClick={() => void loadSession()}>
                Retry Connection
              </button>
            </div>
          </form>
        </section>
      ) : (
        <Suspense
          fallback={
            <div className="card" role="status" aria-live="polite">
              Loading dashboard view...
            </div>
          }
        >
          {activePage === 'overview' && (
            <OverviewPage
              overview={overviewState.data}
              campaigns={campaigns}
              loading={overviewState.loading || campaignsState.loading}
              error={overviewState.error || campaignsState.error}
              onRetry={() => {
                void overviewState.reload()
                void campaignsState.reload()
              }}
              onSelectCampaign={(id) => {
                setSelectedCampaignId(id)
                setActivePage('campaign')
              }}
              onOpenRun={handleOpenRun}
              onQuickAnalyze={(caseId) =>
                void handleRunAnalysis({
                  case_id: caseId,
                  require_secondary_interval_pass: false,
                })
              }
              runningQuick={submitting}
              actionError={overviewActionError}
            />
          )}
          {activePage === 'campaign' && (
            <CampaignDetailsPage
              campaigns={campaigns}
              selectedCampaignId={selectedCampaignId}
              onSelectCampaignId={setSelectedCampaignId}
              detail={campaignDetailState.data}
              loading={campaignDetailState.loading}
              error={campaignDetailState.error}
              onRetry={() => void campaignDetailState.reload()}
              onSubmitAnalysis={handleRunAnalysis}
              submitting={submitting}
              submitError={submitError}
            />
          )}
          {activePage === 'allocation' && <BudgetAllocationPage run={activeRun} />}
          {activePage === 'creative' && <CreativeIntelligencePage run={activeRun} />}
          {activePage === 'experiments' && <ExperimentationPage run={activeRun} />}
          {activePage === 'explanation' && (
            <DecisionExplanationPage run={activeRun} onSubmitApproval={handleSubmitApproval} />
          )}
        </Suspense>
      )}
    </Layout>
  )
}
