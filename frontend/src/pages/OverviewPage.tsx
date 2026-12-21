import { useState } from 'react'
import { Cell, Legend, Pie, PieChart, ResponsiveContainer, Tooltip } from 'recharts'
import type { CampaignSummary, OverviewResponse, RunSummary } from '../types'

interface OverviewPageProps {
  overview: OverviewResponse | null
  campaigns: CampaignSummary[]
  loading: boolean
  error: string | null
  onRetry: () => void
  onSelectCampaign: (campaignId: string) => void
  onOpenRun: (runId: string) => void
  onQuickAnalyze: (caseId: string) => void
  runningQuick: boolean
  actionError: string | null
}

export function OverviewPage({
  overview,
  campaigns,
  loading,
  error,
  onRetry,
  onSelectCampaign,
  onOpenRun,
  onQuickAnalyze,
  runningQuick,
  actionError,
}: OverviewPageProps) {
  const [quickCaseId, setQuickCaseId] = useState('case_41')
  const [searchTerm, setSearchTerm] = useState('')

  if (loading) {
    return (
      <div className="card" role="status" aria-live="polite">
        Loading campaign portfolio overview...
      </div>
    )
  }

  if (error) {
    return (
      <div className="alert alert-error" role="alert">
        <strong>Failed to load overview:</strong> {error}{' '}
        <button type="button" className="btn" onClick={onRetry}>
          Retry
        </button>
      </div>
    )
  }

  if (!overview) {
    return <div className="card">No overview data available.</div>
  }

  const utilizationPct =
    overview.total_available_budget_usd > 0
      ? (overview.baseline_recommended_allocation_usd / overview.total_available_budget_usd) * 100
      : 0

  const pieData = [
    { name: 'Recommended Spend', value: overview.baseline_recommended_allocation_usd },
    { name: 'Unallocated Reserve', value: overview.baseline_unallocated_budget_usd },
  ]

  const filteredCampaigns = campaigns.filter((c) => {
    const q = searchTerm.trim().toLowerCase()
    if (!q) return true
    return (
      c.campaign_id.toLowerCase().includes(q) ||
      c.title.toLowerCase().includes(q) ||
      c.objectives.some((o) => o.toLowerCase().includes(q))
    )
  })

  return (
    <section aria-labelledby="overview-heading">
      <div className="page-title">
        <h2 id="overview-heading" style={{ margin: 0 }}>
          Portfolio Overview
        </h2>
        <span className="badge badge-neutral">
          {overview.total_scored_requests} Scored Requests Across {overview.total_campaigns} Campaigns
        </span>
      </div>

      {actionError && (
        <div className="alert alert-error" role="alert">
          <strong>Action failed:</strong> {actionError}
        </div>
      )}

      <div className="grid-kpi">
        <div className="card kpi-card">
          <span className="kpi-label">Client Campaigns</span>
          <strong className="kpi-value">{overview.total_campaigns}</strong>
          <span className="kpi-sub">Active briefs &amp; SQLite evidence</span>
        </div>
        <div className="card kpi-card">
          <span className="kpi-label">Total Portfolio Budget</span>
          <strong className="kpi-value">
            ${overview.total_available_budget_usd.toLocaleString()}
          </strong>
          <span className="kpi-sub">Across {overview.total_scored_requests} review requests</span>
        </div>
        <div className="card kpi-card">
          <span className="kpi-label">Recommended Allocation</span>
          <strong className="kpi-value">
            ${overview.baseline_recommended_allocation_usd.toLocaleString()}
          </strong>
          <div className="progress-track">
            <div className="progress-fill" style={{ width: `${Math.min(100, utilizationPct)}%` }} />
          </div>
          <span className="kpi-sub">{utilizationPct.toFixed(1)}% evidence-supported</span>
        </div>
        <div className="card kpi-card">
          <span className="kpi-label">Unallocated Safety Reserve</span>
          <strong className="kpi-value">
            ${overview.baseline_unallocated_budget_usd.toLocaleString()}
          </strong>
          <span className="kpi-sub">Withheld for safety/evidence gaps</span>
        </div>
        <div className="card kpi-card kpi-warn">
          <span className="kpi-label">Runs Awaiting Review</span>
          <strong className="kpi-value">{overview.runs_requiring_review}</strong>
          <span className="kpi-sub">Human authorization required</span>
        </div>
      </div>

      <div className="split-2">
        <div className="card">
          <h3 style={{ marginTop: 0 }}>Quick Case Analysis</h3>
          <p style={{ color: 'var(--muted)', fontSize: '0.9rem' }}>
            Run live optimization, statistical confidence intervals, creative QA, and A/B analysis
            for any case ID.
          </p>
          <form
            style={{ display: 'flex', flexWrap: 'wrap', gap: '0.75rem', alignItems: 'end' }}
            onSubmit={(e) => {
              e.preventDefault()
              if (quickCaseId.trim()) onQuickAnalyze(quickCaseId.trim())
            }}
          >
            <label className="field" style={{ flex: '1 1 200px' }}>
              Case ID
              <input
                value={quickCaseId}
                onChange={(e) => setQuickCaseId(e.target.value)}
                placeholder="case_41"
              />
            </label>
            <button type="submit" className="btn btn-primary" disabled={runningQuick}>
              {runningQuick ? 'Analyzing...' : 'Run Analysis'}
            </button>
          </form>
          <div className="chip-row" style={{ marginTop: '0.85rem' }}>
            {[
              { id: 'case_41', label: 'case_41 (Video + A/B)' },
              { id: 'case_50', label: 'case_50 (Image + OCR)' },
              { id: 'case_36', label: 'case_36 (Net Value)' },
            ].map((preset) => (
              <button
                key={preset.id}
                type="button"
                className="btn"
                style={{ fontSize: '0.78rem', padding: '0.35rem 0.7rem' }}
                disabled={runningQuick}
                onClick={() => {
                  setQuickCaseId(preset.id)
                  onQuickAnalyze(preset.id)
                }}
              >
                {preset.label}
              </button>
            ))}
          </div>
        </div>

        <div className="card">
          <h3 style={{ marginTop: 0 }}>Portfolio Budget Utilization</h3>
          <div style={{ width: '100%', height: 205 }}>
            <ResponsiveContainer>
              <PieChart>
                <Pie
                  data={pieData}
                  dataKey="value"
                  nameKey="name"
                  innerRadius={52}
                  outerRadius={78}
                  paddingAngle={3}
                >
                  <Cell fill="#0f7652" />
                  <Cell fill="#cbd9d2" />
                </Pie>
                <Tooltip formatter={(val: number) => `$${val.toLocaleString()}`} />
                <Legend />
              </PieChart>
            </ResponsiveContainer>
          </div>
        </div>
      </div>

      <div className="card">
        <h3 style={{ marginTop: 0 }}>Recent Interactive Analysis Runs ({overview.recent_runs.length})</h3>
        {overview.recent_runs.length === 0 ? (
          <p style={{ color: 'var(--muted)' }}>
            No interactive runs recorded yet. Launch a preset above or open any campaign below.
          </p>
        ) : (
          <div
            tabIndex={0}
            role="region"
            aria-labelledby="recent-runs-caption"
            className="table-wrapper"
          >
            <table>
              <caption id="recent-runs-caption">Recent Analysis Runs</caption>
              <thead>
                <tr>
                  <th scope="col">Run ID</th>
                  <th scope="col">Case</th>
                  <th scope="col">Campaign</th>
                  <th scope="col">Cutoff</th>
                  <th scope="col">Allocated / Budget</th>
                  <th scope="col">Approval State</th>
                  <th scope="col">Action</th>
                </tr>
              </thead>
              <tbody>
                {overview.recent_runs.map((run: RunSummary) => (
                  <tr key={run.run_id}>
                    <th scope="row">{run.run_id}</th>
                    <td>{run.case_id}</td>
                    <td>{run.campaign_id}</td>
                    <td>{run.as_of}</td>
                    <td>
                      ${run.allocated_usd.toFixed(2)} / ${run.budget_usd.toFixed(2)}
                    </td>
                    <td>
                      <span
                        className={`badge ${
                          run.approval_state === 'APPROVED'
                            ? 'badge-ok'
                            : run.approval_state === 'REJECTED'
                              ? 'badge-danger'
                              : 'badge-warn'
                        }`}
                      >
                        {run.approval_state}
                      </span>
                    </td>
                    <td>
                      <button
                        type="button"
                        className="btn"
                        onClick={() => onOpenRun(run.run_id)}
                      >
                        Inspect
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <div className="card">
        <div
          style={{
            display: 'flex',
            justifyContent: 'space-between',
            flexWrap: 'wrap',
            gap: '0.75rem',
            alignItems: 'center',
            marginBottom: '0.85rem',
          }}
        >
          <h3 style={{ margin: 0 }}>
            Client Campaigns ({filteredCampaigns.length} / {campaigns.length})
          </h3>
          <input
            aria-label="Filter campaigns"
            placeholder="Search by ID, brand, or objective..."
            value={searchTerm}
            onChange={(e) => setSearchTerm(e.target.value)}
          />
        </div>
        <div
          tabIndex={0}
          role="region"
          aria-labelledby="campaigns-caption"
          className="table-wrapper"
        >
          <table>
            <caption id="campaigns-caption">30 Client Campaigns from Dataset</caption>
            <thead>
              <tr>
                <th scope="col">Campaign ID</th>
                <th scope="col">Brief Title</th>
                <th scope="col">Requests</th>
                <th scope="col">Total Budget</th>
                <th scope="col">Latest Cutoff</th>
                <th scope="col">Action</th>
              </tr>
            </thead>
            <tbody>
              {filteredCampaigns.map((camp) => (
                <tr key={camp.campaign_id}>
                  <th scope="row">{camp.campaign_id}</th>
                  <td>{camp.title}</td>
                  <td>{camp.request_count}</td>
                  <td>${camp.total_budget_usd.toLocaleString()}</td>
                  <td>{camp.latest_as_of}</td>
                  <td>
                    <button
                      type="button"
                      className="btn"
                      onClick={() => onSelectCampaign(camp.campaign_id)}
                    >
                      Open Details
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </section>
  )
}
