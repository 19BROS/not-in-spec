import { formatDate, num, runHref, short, type Tone } from '../format'
import type { RunStatus, RunSummary } from '../types'
import { Card, Pill } from '../ui'

const CLI = `uv run notinspec demo --config core/examples/sphinx/trio/notinspec.yaml --no-claims`

const STATUS_TONE: Record<RunStatus, Tone> = { queued: 'muted', running: 'info', done: 'ok', error: 'bad' }

/** Runs from the demo folders always have a run.json; from the database only once the worker wrote it. */
function hasDocument(r: RunSummary): boolean {
  return r.document ?? true
}

export function Runs(props: { runs: RunSummary[] }) {
  const fromDb = props.runs.some((r) => r.status !== undefined)
  return (
    <>
      <div className="page-head">
        <h1>Runs</h1>
        <p className="muted">
          {fromDb ? (
            <>Runs in the database: uploads from the GitHub Action and runs imported from the CLI. Newest first.</>
          ) : (
            <>
              Each run is one <code>notinspec demo</code> on a project's docs: ingestion, inventory and claims with
              grounding. Newest first.
            </>
          )}
        </p>
      </div>
      <Card flush>
        {props.runs.length === 0 ? (
          <div className="empty">
            <p>No runs yet. Make one from the repo root:</p>
            <pre className="code">{CLI}</pre>
            <p className="muted">
              Then refresh this page. Runs are read from the database, or from <code>tmp/runs/</code> while it has
              none.
            </p>
          </div>
        ) : (
          <table className="table">
            <thead>
              <tr>
                <th>Project</th>
                <th>Date</th>
                {fromDb && <th>Status</th>}
                <th>Commit</th>
                <th className="num">Files</th>
                <th className="num">Chunks</th>
                <th className="num">Symbols</th>
                <th className="num">Claims kept / claims</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {props.runs.map((r) => {
                const href = runHref(r.id)
                const c = r.counts
                const open = hasDocument(r)
                // a hosted run that is still going: its progress is the page to watch
                const live = r.status === 'queued' || r.status === 'running'
                return (
                  <tr
                    key={r.id}
                    className={open ? 'clickable' : undefined}
                    onClick={open ? () => (window.location.hash = href.slice(1)) : undefined}
                  >
                    <td>
                      {open ? (
                        <a href={href} className="strong">
                          {r.project}
                        </a>
                      ) : (
                        <span className="strong">{r.project}</span>
                      )}
                      <div className="mono small muted">{r.id}</div>
                    </td>
                    <td>{formatDate(r.created_at)}</td>
                    {fromDb && (
                      <td>
                        {r.status && <Pill tone={STATUS_TONE[r.status]}>{r.status}</Pill>}
                        {r.verdict && (
                          <>
                            {' '}
                            <Pill tone={r.verdict === 'pass' ? 'ok' : 'bad'}>gate: {r.verdict}</Pill>
                          </>
                        )}
                        {r.trigger && <div className="small muted">{r.trigger}</div>}
                        {r.status === 'error' && r.error && (
                          <div className="small muted" title={r.error}>
                            {r.error.length > 60 ? `${r.error.slice(0, 60)}…` : r.error}
                          </div>
                        )}
                      </td>
                    )}
                    <td className="mono">{short(r.commit)}</td>
                    <td className="num">{num(c?.files)}</td>
                    <td className="num">{num(c?.chunks)}</td>
                    <td className="num">{num(c?.symbols)}</td>
                    <td className="num">
                      {c?.claims == null ? '–' : `${num(c.claims_kept)} / ${num(c.claims)}`}
                    </td>
                    <td className="num nowrap" onClick={(e) => e.stopPropagation()}>
                      {live && (
                        <>
                          <a href={runHref(r.id, 'progress')}>Progress</a>
                          {(open || r.results) && ' · '}
                        </>
                      )}
                      {open && <a href={href}>Open</a>}
                      {open && r.results && ' · '}
                      {r.results && <a href={runHref(r.id, 'results')}>Results</a>}
                      {!open && !r.results && !live && <span className="muted">–</span>}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        )}
      </Card>
    </>
  )
}
