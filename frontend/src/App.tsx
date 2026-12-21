import { useCallback, useState } from 'react'
import { Layout } from './components/Layout'
import { useAsync } from './hooks/useAsync'
import { BudgetAllocationPage } from './pages/BudgetAllocationPage'
import { CampaignDetailsPage } from './pages/CampaignDetailsPage'
import { CreativeIntelligencePage } from './pages/CreativeIntelligencePage'
import { DecisionExplanationPage } from './pages/DecisionExplanationPage'
import { ExperimentationPage } from './pages/ExperimentationPage'
import { OverviewPage } from './pages/OverviewPage'
import { api } from './services/api'
import type { AnalysisRunPayload, AnalysisRunRecord, PageId } from './types'

export function App() {
  const [activePage, setActivePage] = useState<PageId>('overview')
  const [selectedCampaignId, setSelectedCampaignId] = useState<string>('campaign_01')
  const [activeRun, setActiveRun] = useState<AnalysisRunRecord | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [submitError, setSubmitError] = useState<string | null>(null)
  const [overviewActionError, setOverviewActionError] = useState<string | null>(null)

  const overviewState = useAsync(() => api.getOverview(), [])
  const campaignsState = useAsync(() => api.listCampaigns(), [])
  const campaignDetailState = useAsync(
    () => api.getCampaign(selectedCampaignId),
    [selectedCampaignId],
  )

  const campaigns = campaignsState.data?.campaigns || []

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

  return (
    <Layout activePage={activePage} onNavigate={setActivePage} activeRun={activeRun}>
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
    </Layout>
  )
}
