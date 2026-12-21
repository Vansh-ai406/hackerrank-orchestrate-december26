import { useState } from 'react'
import type { AnalysisRunPayload, CampaignDetail, CampaignSummary } from '../types'

interface CampaignDetailsPageProps {
  campaigns: CampaignSummary[]
  selectedCampaignId: string
  onSelectCampaignId: (id: string) => void
  detail: CampaignDetail | null
  loading: boolean
  error: string | null
  onRetry: () => void
  onSubmitAnalysis: (payload: AnalysisRunPayload) => Promise<void>
  submitting: boolean
  submitError: string | null
}

export function CampaignDetailsPage({
  campaigns,
  selectedCampaignId,
  onSelectCampaignId,
  detail,
  loading,
  error,
  onRetry,
  onSubmitAnalysis,
  submitting,
  submitError,
}: CampaignDetailsPageProps) {
  const [selectedCaseId, setSelectedCaseId] = useState<string>('')
  const [budgetOverride, setBudgetOverride] = useState<string>('')
  const [asOfOverride, setAsOfOverride] = useState<string>('')
  const [questionOverride, setQuestionOverride] = useState<string>('')
  const [strictIntervalGate, setStrictIntervalGate] = useState<boolean>(false)
  const [validationError, setValidationError] = useState<string | null>(null)

  const requests = detail?.requests || []
  const effectiveCaseId =
    selectedCaseId && requests.some((r) => r.case_id === selectedCaseId)
      ? selectedCaseId
      : requests[0]?.case_id || ''
  const activeReq = requests.find((r) => r.case_id === effectiveCaseId)

  async function handleRun(event: React.FormEvent) {
    event.preventDefault()
    setValidationError(null)
    if (!effectiveCaseId) {
      setValidationError('Please select a request case.')
      return
    }
    const parsedBudget = budgetOverride.trim() ? Number(budgetOverride) : undefined
    if (parsedBudget !== undefined && (Number.isNaN(parsedBudget) || parsedBudget <= 0)) {
      setValidationError('Budget override must be a positive USD number.')
      return
    }
    await onSubmitAnalysis({
      case_id: effectiveCaseId,
      campaign_id: selectedCampaignId,
      budget_usd: parsedBudget,
      as_of: asOfOverride.trim() || undefined,
      question: questionOverride.trim() || undefined,
      require_secondary_interval_pass: strictIntervalGate,
    })
  }

  return (
    <section aria-labelledby="campaign-heading">
      <div className="card">
        <h2 id="campaign-heading">Campaign Details & Budget Review Request</h2>
        <label className="field">
          Select Campaign
          <select
            value={selectedCampaignId}
            onChange={(e) => {
              onSelectCampaignId(e.target.value)
              setSelectedCaseId('')
              setBudgetOverride('')
              setAsOfOverride('')
              setQuestionOverride('')
              setValidationError(null)
            }}
          >
            {campaigns.map((c) => (
              <option key={c.campaign_id} value={c.campaign_id}>
                {c.campaign_id} — {c.title}
              </option>
            ))}
          </select>
        </label>
      </div>

      {loading && (
        <div className="card" role="status" aria-live="polite">
          Loading campaign brief and history...
        </div>
      )}

      {error && (
        <div className="alert alert-error" role="alert">
          <strong>Error loading campaign:</strong> {error}{' '}
          <button type="button" className="btn" onClick={onRetry}>
            Retry
          </button>
        </div>
      )}

      {detail && !loading && (
        <>
          <div className="split-2">
            <div className="card">
              <h3>{detail.title}</h3>
              <p>
                <strong>Campaign ID:</strong> {detail.campaign_id}
              </p>
              <p>
                <strong>Eligible Markets:</strong>{' '}
                {detail.eligible_markets.join(', ') || 'None recorded'}
              </p>
              {activeReq && (
                <>
                  <p>
                    <strong>Objective:</strong> {activeReq.objective} ({activeReq.success_event})
                  </p>
                  <p>
                    <strong>Protected Metric:</strong> {activeReq.secondary_metric}{' '}
                    {activeReq.secondary_operator} {activeReq.secondary_limit_pct}%
                  </p>
                  <p>
                    <strong>Budget / Cutoff:</strong> ${activeReq.budget_usd} | as_of{' '}
                    {activeReq.as_of}
                  </p>
                </>
              )}
              <details>
                <summary>View Full Campaign Brief Markdown</summary>
                <pre style={{ whiteSpace: 'pre-wrap', fontSize: '0.85rem' }}>
                  {detail.brief_markdown}
                </pre>
              </details>
            </div>

            <form className="card" onSubmit={handleRun}>
              <h3>Trigger Budget Optimization Analysis</h3>
              {(validationError || submitError) && (
                <div className="alert alert-error" role="alert">
                  {validationError || submitError}
                </div>
              )}
              <div className="form-grid">
                <label className="field">
                  Request Case
                  <select
                    value={effectiveCaseId}
                    onChange={(e) => setSelectedCaseId(e.target.value)}
                  >
                    {requests.map((r) => (
                      <option key={r.case_id} value={r.case_id}>
                        {r.case_id} (${r.budget_usd}, as_of {r.as_of})
                      </option>
                    ))}
                  </select>
                </label>
                <label className="field">
                  Budget Override (USD, optional)
                  <input
                    type="number"
                    min="0.01"
                    step="0.01"
                    placeholder={activeReq?.budget_usd || '100'}
                    value={budgetOverride}
                    onChange={(e) => setBudgetOverride(e.target.value)}
                  />
                </label>
                <label className="field">
                  Cutoff Date Override (YYYY-MM-DD)
                  <input
                    type="date"
                    value={asOfOverride}
                    onChange={(e) => setAsOfOverride(e.target.value)}
                  />
                </label>
              </div>
              <label className="field" style={{ marginBottom: '0.75rem' }}>
                Custom Question / Review Note (optional)
                <textarea
                  rows={3}
                  placeholder={activeReq?.question || ''}
                  value={questionOverride}
                  onChange={(e) => setQuestionOverride(e.target.value)}
                />
              </label>
              <label style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', marginBottom: '1rem' }}>
                <input
                  type="checkbox"
                  checked={strictIntervalGate}
                  onChange={(e) => setStrictIntervalGate(e.target.checked)}
                />
                Enforce conservative 95% Wilson CI gate (withhold spend if upper/lower bound overlaps limit)
              </label>
              <button type="submit" className="btn btn-primary" disabled={submitting || !effectiveCaseId}>
                {submitting ? 'Running Optimization...' : 'Run Analysis'}
              </button>
            </form>
          </div>

          <div className="card">
            <h3>Campaign Request History ({requests.length})</h3>
            <div tabIndex={0} role="region" aria-labelledby="camp-req-cap" className="table-wrapper">
              <table>
                <caption id="camp-req-cap">Historical Requests for {detail.campaign_id}</caption>
                <thead>
                  <tr>
                    <th scope="col">Case ID</th>
                    <th scope="col">As Of</th>
                    <th scope="col">Budget</th>
                    <th scope="col">Objective</th>
                    <th scope="col">Secondary Limit</th>
                    <th scope="col">Action</th>
                  </tr>
                </thead>
                <tbody>
                  {requests.map((req) => (
                    <tr key={req.case_id}>
                      <th scope="row">{req.case_id}</th>
                      <td>{req.as_of}</td>
                      <td>${req.budget_usd}</td>
                      <td>{req.objective}</td>
                      <td>
                        {req.secondary_metric} {req.secondary_operator} {req.secondary_limit_pct}%
                      </td>
                      <td>
                        <button
                          type="button"
                          className="btn"
                          disabled={submitting}
                          onClick={() =>
                            void onSubmitAnalysis({
                              case_id: req.case_id,
                              campaign_id: selectedCampaignId,
                              require_secondary_interval_pass: strictIntervalGate,
                            })
                          }
                        >
                          Analyze Case
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </>
      )}
    </section>
  )
}
