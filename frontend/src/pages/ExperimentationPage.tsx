import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import type { AnalysisRunRecord } from '../types'

interface ExperimentationPageProps {
  run: AnalysisRunRecord | null
}

export function ExperimentationPage({ run }: ExperimentationPageProps) {
  if (!run) {
    return (
      <div className="card">
        No active analysis run selected. Run an analysis to inspect A/B comparisons and proposed tests.
      </div>
    )
  }

  const comparisons = run.row.comparisons
  const analyzed = comparisons.filter((c) => c.status === 'analyzed')
  const proposed = comparisons.filter((c) => c.status === 'proposed')

  return (
    <section aria-labelledby="exp-heading">
      <h2 id="exp-heading">Experimentation & A/B Analysis ({run.case_id})</h2>

      <div className="card">
        <h3>Completed A/B Comparisons ({analyzed.length})</h3>
        {analyzed.length === 0 ? (
          <p>No completed A/B comparisons available by cutoff {run.as_of}.</p>
        ) : (
          analyzed.map((comp) => {
            const armResults = (comp.arm_results as Array<Record<string, unknown>>) || []
            const stat = (comp.statistical_test as Record<string, unknown>) || {}
            const bayes = (comp.bayesian_comparison as Record<string, unknown>) || {}
            const design = (comp.design_validation as Record<string, unknown>) || {}
            const decision = (comp.experiment_decision as Record<string, unknown>) || {}
            const designWarnings = (design.warnings as string[]) || []

            return (
              <div key={String(comp.comparison_id)} className="card">
                <div style={{ display: 'flex', justifyContent: 'space-between', flexWrap: 'wrap', gap: '0.5rem' }}>
                  <h4 style={{ margin: 0 }}>{String(comp.comparison_id)}</h4>
                  <span className="badge badge-ok">{String(decision.verdict || 'Analyzed')}</span>
                </div>
                <p>{String(comp.finding || '')}</p>
                <p>
                  <strong>Design Isolation:</strong>{' '}
                  {design.design_isolated ? 'Isolated single factor' : 'Multi-factor (complete variants only)'}{' '}
                  {stat.p_value != null && (
                    <span>
                      | <strong>p-value:</strong> {Number(stat.p_value).toFixed(4)} ({String(stat.method)})
                    </span>
                  )}{' '}
                  {stat.holm_adjusted_p_value != null && (
                    <span>
                      | <strong>Holm-adjusted p:</strong> {Number(stat.holm_adjusted_p_value).toFixed(4)}
                    </span>
                  )}{' '}
                  {bayes.prob_b_beats_a != null && (
                    <span>
                      | <strong>Bayesian P(B &gt; A):</strong>{' '}
                      {(Number(bayes.prob_b_beats_a) * 100).toFixed(1)}%
                    </span>
                  )}
                </p>
                {designWarnings.length > 0 && (
                  <div className="alert alert-info">{designWarnings.join(' ')}</div>
                )}

                {armResults.length > 0 && (
                  <>
                    <div tabIndex={0} role="region" aria-label="Arm comparison table" className="table-wrapper" style={{ marginBottom: '1rem' }}>
                      <table>
                        <thead>
                          <tr>
                            <th scope="col">Arm</th>
                            <th scope="col">Spend USD</th>
                            <th scope="col">Clicks</th>
                            <th scope="col">Outcomes</th>
                            <th scope="col">Cost / Outcome</th>
                            <th scope="col">Secondary Rate</th>
                          </tr>
                        </thead>
                        <tbody>
                          {armResults.map((arm) => (
                            <tr key={String(arm.arm_id)}>
                              <th scope="row">{String(arm.arm_id)}</th>
                              <td>${Number(arm.spend_usd ?? 0).toFixed(2)}</td>
                              <td>{String(arm.clicks ?? 'N/A')}</td>
                              <td>{String(arm.outcomes ?? 'Pending/Unavailable')}</td>
                              <td>
                                {arm.cost_per_outcome != null
                                  ? `$${Number(arm.cost_per_outcome).toFixed(2)}`
                                  : 'N/A'}
                              </td>
                              <td>
                                {arm.secondary_rate_pct != null
                                  ? `${Number(arm.secondary_rate_pct).toFixed(2)}%`
                                  : 'Unavailable'}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>

                    <div style={{ width: '100%', height: 240 }}>
                      <ResponsiveContainer>
                        <BarChart data={armResults}>
                          <CartesianGrid strokeDasharray="3 3" />
                          <XAxis dataKey="arm_id" />
                          <YAxis yAxisId="left" />
                          <YAxis yAxisId="right" orientation="right" />
                          <Tooltip />
                          <Legend />
                          <Bar yAxisId="left" dataKey="outcomes" name="Outcomes" fill="#0f6b4a" />
                          <Bar yAxisId="right" dataKey="spend_usd" name="Spend USD" fill="#5b8775" />
                        </BarChart>
                      </ResponsiveContainer>
                    </div>
                  </>
                )}
              </div>
            )
          })
        )}
      </div>

      <div className="card">
        <h3>Proposed Follow-Up Tests ({proposed.length})</h3>
        {proposed.length === 0 ? (
          <p>No follow-up A/B test was proposed for this request.</p>
        ) : (
          proposed.map((prop, idx) => {
            const sampleEst = (prop.sample_size_estimate as Record<string, unknown> | undefined)
            const durEst = (prop.duration_estimate as Record<string, unknown> | undefined)
            const testOpts = (prop.test_options as Array<Record<string, unknown>> | undefined) || []

            return (
              <div key={idx} className="card">
                <p>
                  <strong>Arms:</strong> {((prop.arms as string[]) || []).join(' vs ')}
                </p>
                <p>
                  <strong>Varied:</strong> {((prop.varied as string[]) || []).join(', ')} |{' '}
                  <strong>Held Fixed:</strong> {((prop.held_fixed as string[]) || []).join(', ')}
                </p>
                <p>
                  <strong>Decision Rule:</strong> {String(prop.decision_rule || '')}
                </p>
                {sampleEst && (
                  <p>
                    <strong>Power Calculation:</strong> ~{String(sampleEst.required_per_arm)} per arm (
                    {String(sampleEst.total_required)} total) for MDE{' '}
                    {(Number(sampleEst.minimum_detectable_effect) * 100).toFixed(1)} pp at 80% power
                    {durEst && ` — est. ${String(durEst.total_days ?? 'N/A')} days`}
                  </p>
                )}
                {Boolean(prop.slot_selection_explanation) && (
                  <p>
                    <strong>Slot Selection:</strong> {String(prop.slot_selection_explanation)}
                  </p>
                )}
                {testOpts.length > 0 && (
                  <ul>
                    {testOpts.map((opt, oi) => (
                      <li key={oi}>
                        <strong>{String(opt.name)}:</strong> ${Number(opt.estimated_cost_usd ?? 0).toFixed(2)},
                        result by {String(opt.estimated_result_date || 'N/A')} —{' '}
                        {opt.selected
                          ? 'SELECTED'
                          : opt.feasible
                            ? 'Feasible'
                            : `Not feasible (${((opt.reasons_not_feasible as string[]) || []).join(', ')})`}
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            )
          })
        )}
      </div>
    </section>
  )
}
