import { useState } from 'react'
import type { AnalysisRunRecord } from '../types'

interface DecisionExplanationPageProps {
  run: AnalysisRunRecord | null
  onSubmitApproval: (payload: {
    run_id: string
    decision: 'APPROVED' | 'REJECTED' | 'NEEDS_REVISION'
    reviewer: string
    notes: string
  }) => Promise<void>
}

export function DecisionExplanationPage({
  run,
  onSubmitApproval,
}: DecisionExplanationPageProps) {
  const [reviewer, setReviewer] = useState('marketing_lead')
  const [notes, setNotes] = useState('')
  const [saving, setSaving] = useState(false)
  const [statusMessage, setStatusMessage] = useState<string | null>(null)
  const [errorMessage, setErrorMessage] = useState<string | null>(null)

  if (!run) {
    return (
      <div className="card">
        No active analysis run selected. Run an analysis to inspect explanations and record approval.
      </div>
    )
  }

  const approvals = Array.isArray(run.approvals) ? run.approvals : []
  const constraintsApplied = Array.isArray(run.explanation?.constraints_applied)
    ? run.explanation.constraints_applied
    : []
  const selectedPlacements = Array.isArray(run.explanation?.selected)
    ? run.explanation.selected
    : []
  const rejectedPlacements = Array.isArray(run.explanation?.rejected)
    ? run.explanation.rejected
    : []
  const evidenceRefs = Array.isArray(run.row?.evidence_refs) ? run.row.evidence_refs : []

  const canApprove = ['GENERATED', 'PENDING_REVIEW', 'NEEDS_REVISION'].includes(run.approval_state)
  const canReject = ['GENERATED', 'PENDING_REVIEW', 'NEEDS_REVISION'].includes(run.approval_state)
  const canRequestRevision = run.approval_state !== 'NEEDS_REVISION'

  async function handleApproval(decision: 'APPROVED' | 'REJECTED' | 'NEEDS_REVISION') {
    if (!run) return
    setSaving(true)
    setErrorMessage(null)
    setStatusMessage(null)
    try {
      await onSubmitApproval({
        run_id: run.run_id,
        decision,
        reviewer: reviewer.trim() || 'marketing_lead',
        notes: notes.trim(),
      })
      setStatusMessage(
        `Decision ${decision} recorded. Recommendations require manual platform execution — no spend was executed automatically.`,
      )
      setNotes('')
    } catch (err) {
      setErrorMessage(err instanceof Error ? err.message : 'Approval update failed')
    } finally {
      setSaving(false)
    }
  }

  const audit = run.audit || {}

  return (
    <section aria-labelledby="explain-heading">
      <h2 id="explain-heading">Decision Explanation & Human Approval ({run.case_id})</h2>

      <div className="card">
        <h3>Plan Rationale</h3>
        <p>{run.explanation?.rationale || run.row?.rationale || ''}</p>
        <h4>Constraints Applied</h4>
        <ul>
          {constraintsApplied.map((item, idx) => (
            <li key={idx}>{item}</li>
          ))}
        </ul>
      </div>

      <div className="split-2">
        <div className="card">
          <h3>Selected Placements ({selectedPlacements.length})</h3>
          {selectedPlacements.length === 0 ? (
            <p>No placement received budget allocation.</p>
          ) : (
            <ul>
              {selectedPlacements.map((item, idx) => (
                <li key={idx}>
                  <strong>
                    {String(item.ad_variant_id)} ({String(item.region || item.scope_id)}): $
                    {Number(item.allocation_usd).toFixed(2)}
                  </strong>{' '}
                  — {String(item.reason)}
                </li>
              ))}
            </ul>
          )}
        </div>

        <div className="card">
          <h3>Rejected / Unfunded Placements ({rejectedPlacements.length})</h3>
          {rejectedPlacements.length === 0 ? (
            <p>All evaluated placements were funded.</p>
          ) : (
            <ul>
              {rejectedPlacements.map((item, idx) => (
                <li key={idx}>
                  <strong>
                    {String(item.ad_variant_id)} ({String(item.region || item.scope_id)}):
                  </strong>{' '}
                  {String(item.reason)}
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>

      <div className="card">
        <h3>Human Authorization Workflow (Current State: {run.approval_state})</h3>
        <p>
          Approvals are logged in the audit trail. This system never automatically executes ad spend.
        </p>
        {statusMessage && (
          <div className="alert alert-info" role="status">
            {statusMessage}
          </div>
        )}
        {errorMessage && (
          <div className="alert alert-error" role="alert">
            {errorMessage}
          </div>
        )}
        <div className="form-grid">
          <label className="field">
            Reviewer Name
            <input value={reviewer} onChange={(e) => setReviewer(e.target.value)} />
          </label>
          <label className="field">
            Review Notes
            <input
              value={notes}
              placeholder="Document evidence or constraint rationale..."
              onChange={(e) => setNotes(e.target.value)}
            />
          </label>
        </div>
        <div style={{ display: 'flex', gap: '0.75rem', flexWrap: 'wrap' }}>
          <button
            type="button"
            className="btn btn-primary"
            disabled={saving || !canApprove}
            onClick={() => handleApproval('APPROVED')}
          >
            Approve Plan
          </button>
          <button
            type="button"
            className="btn"
            disabled={saving || !canRequestRevision}
            onClick={() => handleApproval('NEEDS_REVISION')}
          >
            Request Revision
          </button>
          <button
            type="button"
            className="btn btn-danger"
            disabled={saving || !canReject}
            onClick={() => handleApproval('REJECTED')}
          >
            Reject Plan
          </button>
        </div>

        {approvals.length > 0 && (
          <div style={{ marginTop: '1rem' }}>
            <h4>Approval Audit Log</h4>
            <ul>
              {approvals.map((apr) => (
                <li key={String(apr.approval_id)}>
                  {String(apr.created_at)}: <strong>{String(apr.new_state)}</strong> by{' '}
                  {String(apr.reviewer)} {apr.notes ? `— "${String(apr.notes)}"` : ''}
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>

      <div className="card">
        <h3>Reproducibility Audit Record</h3>
        <p style={{ fontSize: '0.88rem', color: 'var(--muted)' }}>
          <strong>Run ID:</strong> {String(audit.run_id || run.run_id)} |{' '}
          <strong>Engine:</strong> {String(audit.engine_version || '2.0.0')} |{' '}
          <strong>Optimizer:</strong> {String(audit.optimizer_method || 'N/A')} |{' '}
          <strong>Dataset SHA-256 prefix:</strong> {String(audit.dataset_checksum || 'N/A')} |{' '}
          <strong>Runtime:</strong> {String(audit.runtime_ms ?? 'N/A')} ms |{' '}
          <strong>Auto-spend executed:</strong> {String(audit.auto_spend_executed ?? false)}
        </p>
      </div>

      <div className="card">
        <h3>Source Evidence References ({evidenceRefs.length})</h3>
        <div tabIndex={0} role="region" aria-labelledby="refs-cap" className="table-wrapper">
          <table>
            <caption id="refs-cap">Cited Evidence Sources</caption>
            <thead>
              <tr>
                <th scope="col">Source ID</th>
                <th scope="col">Support Note</th>
              </tr>
            </thead>
            <tbody>
              {evidenceRefs.map((ref) => (
                <tr key={ref.source_id}>
                  <th scope="row">{ref.source_id}</th>
                  <td>{ref.detail}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </section>
  )
}
