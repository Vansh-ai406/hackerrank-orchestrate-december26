import { useState } from 'react'
import type { AnalysisRunRecord } from '../types'

interface CreativeIntelligencePageProps {
  run: AnalysisRunRecord | null
}

const API_BASE = import.meta.env.VITE_API_BASE || ''

function AssetImagePreview({ src, alt }: { src: string; alt: string }) {
  const [failed, setFailed] = useState(false)
  if (failed) {
    return (
      <div className="alert alert-error" style={{ margin: 0 }}>
        Preview image could not be loaded from <code>{src}</code>.
      </div>
    )
  }
  return (
    <img
      className="media-preview"
      src={src}
      alt={alt}
      onError={() => setFailed(true)}
    />
  )
}

export function CreativeIntelligencePage({ run }: CreativeIntelligencePageProps) {
  if (!run) {
    return (
      <div className="card">
        No active analysis run selected. Run an analysis first to inspect multimodal creative QA.
      </div>
    )
  }

  const analyses = Array.isArray(run.creative) ? run.creative : []
  const recs = Array.isArray(run.row?.creative_recommendations)
    ? run.row.creative_recommendations
    : []

  return (
    <section aria-labelledby="creative-heading">
      <div className="page-title">
        <h2 id="creative-heading" style={{ margin: 0 }}>
          Multimodal Creative Intelligence ({run.case_id})
        </h2>
        <span className="badge badge-neutral">{analyses.length} Creative Variant(s) Inspected</span>
      </div>

      <div className="card">
        <h3 style={{ marginTop: 0 }}>Creative Guidance &amp; Recommendations</h3>
        {recs.length === 0 ? (
          <p style={{ margin: 0, color: 'var(--muted)' }}>
            This request asks for rollout allocation/testing rather than a new copy edit; asset
            integrity, OCR checks, signed clearance rules, and linked historical performance are shown
            for every candidate creative below.
          </p>
        ) : (
          <ul style={{ marginBottom: 0 }}>
            {recs.map((rec, idx) => (
              <li key={idx}>
                <strong>
                  {String(rec.ad_variant_id)} — {String(rec.element)}:
                </strong>{' '}
                {String(rec.proposed_change)} <em>({String(rec.reason)})</em>
              </li>
            ))}
          </ul>
        )}
      </div>

      {analyses.length === 0 ? (
        <div className="card">No candidate creative assets recorded for this run.</div>
      ) : (
        <div className="split-2">
          {analyses.map((item) => {
            const adId = String(item.ad_id)
            const assets = (item.assets as Array<Record<string, unknown>>) || []
            const assetUrls =
              (item.asset_media_urls as string[]) ||
              (item.media_url ? [String(item.media_url)] : [])
            const validation = (item.validation as Record<string, unknown>) || {}
            const checks = (validation.checks as Array<Record<string, unknown>>) || []
            const perf = item.performance_summary as Record<string, unknown> | undefined
            const reviewReasons = (validation.review_reasons as string[]) || []

            return (
              <article key={adId} className="card">
                <div
                  style={{
                    display: 'flex',
                    justifyContent: 'space-between',
                    alignItems: 'center',
                    gap: '0.5rem',
                  }}
                >
                  <h3 style={{ margin: 0, fontSize: '1.15rem' }}>{adId}</h3>
                  <span
                    className={`badge ${
                      validation.review_required ? 'badge-warn' : 'badge-ok'
                    }`}
                  >
                    {validation.review_required ? 'Human Review Required' : 'QA Passed'}
                  </span>
                </div>

                {perf && (
                  <div className="mini-stats">
                    <div className="mini-stat">
                      <span>Recommended</span>
                      <strong>${Number(perf.recommended_allocation_usd ?? 0).toFixed(2)}</strong>
                    </div>
                    <div className="mini-stat">
                      <span>Hist. Spend</span>
                      <strong>${Number(perf.historical_spend_usd ?? 0).toFixed(2)}</strong>
                    </div>
                    <div className="mini-stat">
                      <span>Outcomes</span>
                      <strong>
                        {perf.qualifying_outcomes != null
                          ? String(perf.qualifying_outcomes)
                          : 'Pending'}
                      </strong>
                    </div>
                    <div className="mini-stat">
                      <span>Cost / Outcome</span>
                      <strong>
                        {perf.cpo_usd != null ? `$${Number(perf.cpo_usd).toFixed(2)}` : 'N/A'}
                      </strong>
                    </div>
                  </div>
                )}

                {Boolean(item.ad_copy || item.cta) && (
                  <div className="quote-box">
                    <strong>Ad Copy:</strong> {String(item.ad_copy || 'N/A')}
                    <div style={{ marginTop: '0.25rem', fontSize: '0.82rem', color: 'var(--muted)' }}>
                      <strong>Platform CTA:</strong> {String(item.cta || 'None')} ·{' '}
                      <strong>Causal Credit:</strong>{' '}
                      {validation.causal_attribution_supported
                        ? 'Supported by isolating A/B experiment'
                        : 'Correlational only (no isolating single-feature test)'}
                    </div>
                  </div>
                )}

                {assets.map((asset, i) => {
                  const observations = (asset.observations as Array<Record<string, unknown>>) || []
                  const ocrText = (asset.ocr_text as string[]) || []
                  const ocrDetails = asset.ocr_details as Record<string, unknown> | undefined
                  const frames = (asset.frames as Array<Record<string, unknown>>) || []
                  const segments = (asset.segment_metrics as Array<Record<string, unknown>>) || []
                  const rawUrl = assetUrls[i]
                  const mediaUrl = rawUrl ? `${API_BASE}${rawUrl}` : null
                  const isVideo = String(asset.path || '').endsWith('.mp4')

                  return (
                    <div key={i} style={{ marginTop: i > 0 ? '1rem' : '0.5rem' }}>
                      {mediaUrl && (
                        <div className="media-stage">
                          {isVideo ? (
                            <video
                              className="media-preview"
                              controls
                              preload="metadata"
                              src={mediaUrl}
                            />
                          ) : (
                            <AssetImagePreview
                              src={mediaUrl}
                              alt={`Creative asset ${i + 1} for ${adId}`}
                            />
                          )}
                        </div>
                      )}

                      <div className="chip-row">
                        <span className="badge badge-neutral">
                          {isVideo
                            ? `Video · ${String(asset.duration_seconds ?? '?')}s`
                            : 'Static Image'}
                        </span>
                        {observations.map((obs, oi) => (
                          <span key={oi} className="badge badge-neutral">
                            {String(obs.type).replace(/_/g, ' ')}: {String(obs.value)}
                          </span>
                        ))}
                        {checks.map((chk, ci) => (
                          <span
                            key={`chk-${ci}`}
                            className={`badge ${chk.passed ? 'badge-ok' : 'badge-danger'}`}
                          >
                            {String(chk.check).replace(/_/g, ' ')}: {chk.passed ? 'PASS' : 'FAIL'}
                          </span>
                        ))}
                      </div>

                      {isVideo && frames.length > 0 && (
                        <div style={{ marginTop: '0.7rem' }}>
                          <strong style={{ fontSize: '0.86rem' }}>
                            Sampled Video Keyframes ({frames.length})
                          </strong>
                          <div
                            style={{
                              display: 'grid',
                              gridTemplateColumns: 'repeat(auto-fit, minmax(110px, 1fr))',
                              gap: '0.55rem',
                              marginTop: '0.45rem',
                            }}
                          >
                            {frames.map((frame, fi) => {
                              const thumb = frame.thumbnail_data_url
                                ? String(frame.thumbnail_data_url)
                                : null
                              const frameOcr = (frame.ocr_text as string[]) || []
                              return (
                                <div
                                  key={fi}
                                  style={{
                                    border: '1px solid var(--border)',
                                    borderRadius: '8px',
                                    padding: '0.35rem',
                                    background: 'var(--surface-muted)',
                                    fontSize: '0.75rem',
                                  }}
                                >
                                  {thumb && (
                                    <img
                                      src={thumb}
                                      alt={`Frame at ${(Number(frame.timestamp_ms) / 1000).toFixed(1)}s`}
                                      style={{
                                        width: '100%',
                                        height: '90px',
                                        objectFit: 'cover',
                                        borderRadius: '5px',
                                      }}
                                    />
                                  )}
                                  <div style={{ fontWeight: 700, marginTop: '0.25rem' }}>
                                    {(Number(frame.timestamp_ms) / 1000).toFixed(1)}s
                                    {frame.is_opening_scene ? ' (Opening)' : ''}
                                  </div>
                                  {frameOcr.length > 0 && (
                                    <div style={{ color: 'var(--accent-strong)', marginTop: '0.15rem' }}>
                                      &ldquo;{frameOcr.join(' ')}&rdquo;
                                    </div>
                                  )}
                                </div>
                              )
                            })}
                          </div>
                        </div>
                      )}

                      <div style={{ marginTop: '0.55rem', fontSize: '0.88rem' }}>
                        <strong>On-Creative Text (OCR):</strong>{' '}
                        {ocrText.length > 0 ? (
                          <span className="badge badge-ok">&ldquo;{ocrText.join(' | ')}&rdquo;</span>
                        ) : (
                          <span style={{ color: 'var(--muted)' }}>
                            {isVideo && frames.length === 0
                              ? 'Play video preview above to review on-screen text'
                              : 'No overlay text detected'}
                          </span>
                        )}
                        {ocrDetails && Boolean(ocrDetails.language_or_script) && (
                          <span style={{ color: 'var(--muted)', marginLeft: '0.5rem', fontSize: '0.8rem' }}>
                            ({String(ocrDetails.engine)} · {String(ocrDetails.language_or_script)})
                          </span>
                        )}
                      </div>

                      {segments.length > 0 && (
                        <div style={{ marginTop: '0.5rem', fontSize: '0.86rem' }}>
                          <strong>Observed Playback Segments:</strong>
                          <ul style={{ margin: '0.3rem 0 0' }}>
                            {segments.map((seg, si) => (
                              <li key={si}>
                                {(Number(seg.segment_start_ms) / 1000).toFixed(1)}s–
                                {(Number(seg.segment_end_ms) / 1000).toFixed(1)}s:{' '}
                                {String(seg.playbacks_at_start)} playbacks, {String(seg.cta_clicks)} CTA clicks
                              </li>
                            ))}
                          </ul>
                        </div>
                      )}

                      <details style={{ marginTop: '0.6rem', fontSize: '0.78rem', color: 'var(--muted)' }}>
                        <summary style={{ cursor: 'pointer', fontWeight: 600 }}>
                          Audit Checksum &amp; File Reference
                        </summary>
                        <div style={{ marginTop: '0.35rem' }}>
                          <div>File: <code>{String(asset.path)}</code></div>
                          <div>SHA-256: <code>{String(asset.sha256 || 'N/A')}</code></div>
                        </div>
                      </details>
                    </div>
                  )
                })}

                {reviewReasons.length > 0 && (
                  <div className="alert alert-warn" style={{ marginTop: '0.75rem', marginBottom: 0 }}>
                    <strong>Review Flag:</strong> {reviewReasons.join(' ')}
                  </div>
                )}
              </article>
            )
          })}
        </div>
      )}
    </section>
  )
}
