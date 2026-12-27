import type { ReactNode } from 'react'
import type { AnalysisRunRecord, PageId, SessionStatus } from '../types'

interface LayoutProps {
  activePage: PageId
  onNavigate: (page: PageId) => void
  activeRun: AnalysisRunRecord | null
  session?: SessionStatus | null
  onLogout?: () => void
  children: ReactNode
}

const PAGES: Array<{ id: PageId; label: string }> = [
  { id: 'overview', label: '1. Overview' },
  { id: 'campaign', label: '2. Campaign Details' },
  { id: 'allocation', label: '3. Budget Allocation' },
  { id: 'creative', label: '4. Creative Intelligence' },
  { id: 'experiments', label: '5. Experimentation' },
  { id: 'explanation', label: '6. Decision Explanation' },
]

export function Layout({
  activePage,
  onNavigate,
  activeRun,
  session,
  onLogout,
  children,
}: LayoutProps) {
  return (
    <>
      <a className="skip-link" href="#main-content">
        Skip to main content
      </a>
      <header className="app-header">
        <div className="header-inner">
          <div>
            <p className="eyebrow">Marketing Decision-Support Workbench</p>
            <h1>Are the Campaigns Working?</h1>
            <p className="header-sub">
              Evidence-grounded budget optimization, uncertainty quantification, creative QA &amp; human approval
            </p>
          </div>
          <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '0.6rem' }}>
            {activeRun ? (
              <div className="run-pill" aria-live="polite">
                <span>Active Case:</span>
                <strong>{activeRun.case_id}</strong>
                <span>·</span>
                <span>{activeRun.campaign_id}</span>
                <span
                  className={`badge ${
                    activeRun.approval_state === 'APPROVED'
                      ? 'badge-ok'
                      : activeRun.approval_state === 'REJECTED'
                        ? 'badge-danger'
                        : 'badge-warn'
                  }`}
                >
                  {activeRun.approval_state}
                </span>
              </div>
            ) : (
              <div className="run-pill">Select a campaign or run a case to inspect</div>
            )}
            {session?.auth_required && session.authenticated && (
              <div className="run-pill">
                <span>Role:</span>
                <strong>{session.role || 'authenticated'}</strong>
                {onLogout && (
                  <button
                    type="button"
                    className="btn"
                    style={{ padding: '0.2rem 0.6rem', fontSize: '0.75rem' }}
                    onClick={onLogout}
                  >
                    Sign Out
                  </button>
                )}
              </div>
            )}
          </div>
        </div>
      </header>
      <nav className="nav-bar" aria-label="Dashboard sections">
        <ul className="nav-list">
          {PAGES.map((page) => (
            <li key={page.id}>
              <button
                type="button"
                className="nav-btn"
                aria-current={activePage === page.id ? 'page' : undefined}
                onClick={() => onNavigate(page.id)}
              >
                {page.label}
              </button>
            </li>
          ))}
        </ul>
      </nav>
      <main id="main-content" className="main-content" tabIndex={-1}>
        {children}
      </main>
    </>
  )
}
