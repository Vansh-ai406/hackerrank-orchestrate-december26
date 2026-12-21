import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Legend,
  Pie,
  PieChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import type { AnalysisRunRecord } from '../types'

interface BudgetAllocationPageProps {
  run: AnalysisRunRecord | null
}

export function BudgetAllocationPage({ run }: BudgetAllocationPageProps) {
  if (!run) {
    return (
      <div className="card">
        No active analysis run selected. Trigger an analysis from Campaign Details or Overview.
      </div>
    )
  }

  const allocations = run.row.allocations
  const metrics = run.row.decision_metrics
  const scopes = run.scope_directory || {}
  const optimization = (run.trace?.decision as Record<string, unknown> | undefined)?.optimization as
    | Record<string, unknown>
    | undefined
  const baselineRes = (optimization?.ranked_baseline as Record<string, unknown> | undefined) || {}
  const optimizedRes = (optimization?.optimized_result as Record<string, unknown> | undefined) || {}

  const chartData = metrics.map((m) => {
    const matched = allocations.find(
      (a) => a.ad_variant_id === m.ad_variant_id && a.scope.scope_id === m.scope.scope_id,
    )
    const region = scopes[m.scope.scope_id]?.region || m.scope.scope_id
    return {
      label: `${m.ad_variant_id} · ${region}`,
      recommended_usd: matched ? matched.allocation_usd : 0,
      historical_spend_usd: m.spend_usd,
    }
  })

  const marketTotals = new Map<string, { market: string; recommended_usd: number; historical_spend_usd: number }>()
  for (const m of metrics) {
    const region = scopes[m.scope.scope_id]?.region || m.scope.scope_id
    const matched = allocations.find(
      (a) => a.ad_variant_id === m.ad_variant_id && a.scope.scope_id === m.scope.scope_id,
    )
    const cur = marketTotals.get(region) || {
      market: region,
      recommended_usd: 0,
      historical_spend_usd: 0,
    }
    cur.recommended_usd = Number((cur.recommended_usd + (matched ? matched.allocation_usd : 0)).toFixed(2))
    cur.historical_spend_usd = Number((cur.historical_spend_usd + m.spend_usd).toFixed(2))
    marketTotals.set(region, cur)
  }
  const marketData = Array.from(marketTotals.values())

  const warningCount = metrics.filter((m) => m.confidence?.needs_more_evidence).length

  const utilizationPct = run.budget_usd > 0 ? (run.allocated_usd / run.budget_usd) * 100 : 0
  const budgetPieData = [
    { name: 'Recommended', value: run.allocated_usd },
    { name: 'Unallocated', value: run.unallocated_budget_usd },
  ]

  return (
    <section aria-labelledby="alloc-heading">
      <div className="page-title">
        <h2 id="alloc-heading" style={{ margin: 0 }}>
          Budget Allocation &amp; Statistical Confidence ({run.case_id})
        </h2>
        <span className="badge badge-neutral">
          {String(optimization?.status || run.optimization_status)}
        </span>
      </div>
      <div className="grid-kpi">
        <div className="card kpi-card">
          <span className="kpi-label">Request Budget</span>
          <strong className="kpi-value">${run.budget_usd.toFixed(2)}</strong>
          <span className="kpi-sub">Cutoff {run.as_of}</span>
        </div>
        <div className="card kpi-card">
          <span className="kpi-label">Recommended Spend</span>
          <strong className="kpi-value">${run.allocated_usd.toFixed(2)}</strong>
          <div className="progress-track">
            <div className="progress-fill" style={{ width: `${Math.min(100, utilizationPct)}%` }} />
          </div>
          <span className="kpi-sub">{utilizationPct.toFixed(1)}% of budget</span>
        </div>
        <div className="card kpi-card">
          <span className="kpi-label">Unallocated Budget</span>
          <strong className="kpi-value">${run.unallocated_budget_usd.toFixed(2)}</strong>
          <span className="kpi-sub">Protected / unsupported reserve</span>
        </div>
        <div className="card kpi-card">
          <span className="kpi-label">Budget Split</span>
          <div style={{ width: '100%', height: 110 }}>
            <ResponsiveContainer>
              <PieChart>
                <Pie data={budgetPieData} dataKey="value" nameKey="name" innerRadius={26} outerRadius={44}>
                  <Cell fill="#0f7652" />
                  <Cell fill="#cbd9d2" />
                </Pie>
                <Tooltip formatter={(val: number) => `$${val.toFixed(2)}`} />
              </PieChart>
            </ResponsiveContainer>
          </div>
        </div>
      </div>

      {warningCount > 0 && (
        <div className="alert alert-info">
          <strong>Uncertainty & Constraint Notice:</strong> {warningCount} candidate placement(s) have
          confidence intervals overlapping the protected-metric threshold or limited sample size.
          Treat projected outcomes as historical estimates, not causal guarantees.
        </div>
      )}

      {optimization && (
        <div className="card">
          <h3>Ranked Baseline vs Constrained Optimizer Comparison</h3>
          <p>{String(optimization.message || '')}</p>
          <div tabIndex={0} role="region" aria-labelledby="opt-comp-cap" className="table-wrapper">
            <table>
              <caption id="opt-comp-cap">
                Allocation Comparison on Historical Delivery Segments
              </caption>
              <thead>
                <tr>
                  <th scope="col">Method</th>
                  <th scope="col">Allocated USD</th>
                  <th scope="col">Unallocated USD</th>
                  <th scope="col">Projected Outcomes (Est.)</th>
                  <th scope="col">Projected Net Value (Est.)</th>
                  <th scope="col">Within Historical Spend</th>
                </tr>
              </thead>
              <tbody>
                <tr>
                  <th scope="row">Ranked Baseline</th>
                  <td>${Number(baselineRes.allocated_usd ?? 0).toFixed(2)}</td>
                  <td>${Number(baselineRes.unallocated_usd ?? 0).toFixed(2)}</td>
                  <td>{String(baselineRes.estimated_outcomes ?? 'N/A')}</td>
                  <td>
                    {baselineRes.estimated_net_value_usd != null
                      ? `$${Number(baselineRes.estimated_net_value_usd).toFixed(2)}`
                      : 'N/A'}
                  </td>
                  <td>{String(baselineRes.within_historical_spend_support ?? 'N/A')}</td>
                </tr>
                <tr>
                  <th scope="row">Selected ({String(optimization.method || 'optimizer')})</th>
                  <td>${Number(optimizedRes.allocated_usd ?? run.allocated_usd).toFixed(2)}</td>
                  <td>${Number(optimizedRes.unallocated_usd ?? run.unallocated_budget_usd).toFixed(2)}</td>
                  <td>{String(optimizedRes.estimated_outcomes ?? 'N/A')}</td>
                  <td>
                    {optimizedRes.estimated_net_value_usd != null
                      ? `$${Number(optimizedRes.estimated_net_value_usd).toFixed(2)}`
                      : 'N/A'}
                  </td>
                  <td>{String(optimizedRes.within_historical_spend_support ?? 'N/A')}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      )}

      <div className="split-2">
        <div className="card">
          <h3>Recommended Spend by Ad & Placement</h3>
          {chartData.length === 0 ? (
            <p>No candidate placements available for chart display.</p>
          ) : (
            <div style={{ width: '100%', height: 300 }}>
              <ResponsiveContainer>
                <BarChart data={chartData}>
                  <CartesianGrid strokeDasharray="3 3" />
                  <XAxis dataKey="label" />
                  <YAxis />
                  <Tooltip />
                  <Legend />
                  <Bar dataKey="recommended_usd" name="Recommended USD" fill="#0f6b4a" />
                  <Bar dataKey="historical_spend_usd" name="Historical Spend USD" fill="#82a697" />
                </BarChart>
              </ResponsiveContainer>
            </div>
          )}
        </div>

        <div className="card">
          <h3>Recommended Spend by Market</h3>
          {marketData.length === 0 ? (
            <p>No market allocation data available.</p>
          ) : (
            <div style={{ width: '100%', height: 300 }}>
              <ResponsiveContainer>
                <BarChart data={marketData}>
                  <CartesianGrid strokeDasharray="3 3" />
                  <XAxis dataKey="market" />
                  <YAxis />
                  <Tooltip />
                  <Legend />
                  <Bar dataKey="recommended_usd" name="Recommended USD" fill="#0a4d35" />
                  <Bar dataKey="historical_spend_usd" name="Historical Spend USD" fill="#a8c3b7" />
                </BarChart>
              </ResponsiveContainer>
            </div>
          )}
        </div>
      </div>

      <div className="card">
        <h3>Candidate Performance, 95% Wilson CI, Bayesian Posterior & Cost CI</h3>
        <div tabIndex={0} role="region" aria-labelledby="perf-cap" className="table-wrapper">
          <table>
            <caption id="perf-cap">Decision Metrics & Statistical Uncertainty</caption>
            <thead>
              <tr>
                <th scope="col">Ad / Market</th>
                <th scope="col">Historical Spend</th>
                <th scope="col">Outcomes</th>
                <th scope="col">Primary & 95% Poisson Cost CI</th>
                <th scope="col">Secondary & 95% Wilson CI / Bayes</th>
                <th scope="col">Confidence Category</th>
              </tr>
            </thead>
            <tbody>
              {metrics.map((m) => {
                const ci = m.secondary.confidence_interval
                const bayes = m.secondary.bayesian_posterior
                const costCi = m.confidence?.cost_per_outcome_interval
                const scopeInfo = scopes[m.scope.scope_id]
                return (
                  <tr key={`${m.ad_variant_id}-${m.scope.scope_id}`}>
                    <th scope="row">
                      {m.ad_variant_id} · {scopeInfo?.region || m.scope.scope_id}
                      {scopeInfo?.placement && (
                        <div style={{ fontWeight: 400, fontSize: '0.78rem', color: 'var(--muted)' }}>
                          {scopeInfo.platform} {scopeInfo.placement} ({m.scope.scope_id})
                        </div>
                      )}
                    </th>
                    <td>${m.spend_usd.toFixed(2)}</td>
                    <td>{m.qualifying_outcomes ?? 'N/A'}</td>
                    <td>
                      {m.primary.value !== null ? `${m.primary.value} ${m.primary.unit}` : 'Unavailable'} (
                      {m.primary.status})
                      {costCi && costCi.lower_bound != null && costCi.upper_bound != null && (
                        <div style={{ fontSize: '0.78rem', color: 'var(--muted)' }}>
                          CPO 95% CI: [${costCi.lower_bound.toFixed(2)}, ${costCi.upper_bound.toFixed(2)}]
                        </div>
                      )}
                    </td>
                    <td>
                      {m.secondary.value !== null ? `${m.secondary.value}%` : m.secondary.status}{' '}
                      {ci && (
                        <span>
                          [{ci.lower_bound.toFixed(2)}%, {ci.upper_bound.toFixed(2)}%] (n={ci.sample_size})
                        </span>
                      )}{' '}
                      <span className={`badge ${m.secondary.meets_limit ? 'badge-ok' : 'badge-danger'}`}>
                        {m.secondary.meets_limit ? 'Point Pass' : 'Fail/Unproven'}
                      </span>
                      {bayes && (
                        <div style={{ fontSize: '0.78rem', color: 'var(--muted)' }}>
                          Bayes posterior: {bayes.point_estimate.toFixed(2)}% [{bayes.lower_bound.toFixed(2)}%,{' '}
                          {bayes.upper_bound.toFixed(2)}%]
                        </div>
                      )}
                    </td>
                    <td>
                      <span
                        className={`badge ${
                          m.confidence?.needs_more_evidence ? 'badge-warn' : 'badge-ok'
                        }`}
                      >
                        {m.confidence?.confidence_category || 'unknown'}
                      </span>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      </div>
    </section>
  )
}
