import { useEffect, useRef, useState } from 'react'
import { NotFoundError, getProgress, getResults } from '../api'
import { formatDate, num, pct, runHref, type Tone } from '../format'
import { LEVELS, type ProgressStatus, type ProgressStep, type RunProgress, type RunResults, type RunStatus } from '../types'
import { Bar, Card, Message, Pill } from '../ui'

// Run progress (design screen 2, docs/design/README.md): the steps of a hosted run while the
// worker goes, read from GET /api/runs/<id> (notinspec.db.progress, #121) and polled until the
// run is done or failed. Counts only, never a score. Once models answer, the results so far are
// read too (GET /api/runs/<id>/results), at most every 15 s and one request at a time, because each
// is the whole document from the database the worker writes to. Every level shows its numbers as
// soon as it has them, per model and mode, never averaged.

const POLL_MS = 3000
const RESULTS_MS = 15000

const RUN_TONE: Record<RunStatus, Tone> = { queued: 'muted', running: 'info', done: 'ok', error: 'bad' }
const STEP_TONE: Record<ProgressStatus, Tone> = {
  pending: 'muted',
  running: 'info',
  done: 'ok',
  failed: 'bad',
  skipped: 'muted',
}
const STEP_LABEL: Record<ProgressStatus, string> = {
  pending: 'waiting',
  running: 'in progress',
  done: 'done',
  failed: 'failed',
  skipped: 'skipped',
}

function time(iso: string): string {
  return new Date(iso).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false })
}

/** "paused until 14:05" today, "paused until 6 Dec 2026, 00:15" on another day */
function until(iso: string): string {
  const d = new Date(iso)
  return d.toDateString() === new Date().toDateString()
    ? d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit', hour12: false })
    : formatDate(iso)
}

function StepIcon(props: { status: ProgressStatus }) {
  const s = props.status
  if (s === 'done') return <span className="step-icon done">✓</span>
  if (s === 'failed') return <span className="step-icon failed">✕</span>
  if (s === 'running') return <span className="step-icon running" />
  return <span className="step-icon idle" />
}

function stepCounts(s: ProgressStep): string | null {
  return s.total != null ? `${num(s.done ?? 0)} / ${num(s.total)} answers` : null
}

function Pipeline(props: { steps: ProgressStep[] }) {
  return (
    <Card title="Pipeline">
      <ol className="steps">
        {props.steps.map((s) => {
          const counts = stepCounts(s)
          const paused = s.retry_at != null && s.status === 'running'
          return (
            <li key={s.id} className={`step ${s.status}`}>
              <StepIcon status={s.status} />
              <div className="step-text">
                <div className="step-label">
                  {s.label}
                  {s.status !== 'done' && <Pill tone={STEP_TONE[s.status]}>{STEP_LABEL[s.status]}</Pill>}
                </div>
                {counts && s.status !== 'pending' && <div className="small muted">{counts}</div>}
                {paused && s.retry_at && (
                  <div className="small tone-text-warn">paused, the worker goes on at {until(s.retry_at)}</div>
                )}
                {/* of a paused step the detail is the same pause, in UTC */}
                {s.detail && !paused && <div className="small muted">{s.detail}</div>}
              </div>
            </li>
          )
        })}
      </ol>
    </Card>
  )
}

/** The steps' start and end times as log lines, oldest first (the worker keeps no other log). */
function Activity(props: { steps: ProgressStep[] }) {
  const lines = props.steps
    .flatMap((s) => [
      s.started_at ? { at: s.started_at, text: `${s.id.padEnd(7)} started` } : null,
      s.finished_at ? { at: s.finished_at, text: `${s.id.padEnd(7)} ${s.status}${s.detail ? `  ${s.detail}` : ''}` } : null,
    ])
    .filter((l): l is { at: string; text: string } => l !== null)
    .sort((a, b) => a.at.localeCompare(b.at))
  return (
    <Card title="Activity">
      {lines.length === 0 ? (
        <p className="muted">Nothing yet.</p>
      ) : (
        <pre className="code log">{lines.map((l) => `${time(l.at)}  ${l.text}`).join('\n')}</pre>
      )}
    </Card>
  )
}

function Overall(props: { progress: RunProgress }) {
  const { progress } = props
  const steps = progress.steps
  // a done run may have a failed step (claims failed, #164): it ended, the run went on
  const over = progress.status === 'done'
  const current =
    steps.find((s) => s.status === 'running') ?? (over ? undefined : steps.find((s) => s.status === 'failed'))
  const finished = steps.filter(
    (s) => s.status === 'done' || s.status === 'skipped' || (over && s.status === 'failed'),
  ).length
  const counted = current?.total != null
  const head =
    progress.status === 'queued'
      ? 'Waiting for a worker'
      : steps.length === 0
        ? 'No pipeline steps recorded for this run'
        : current
          ? `Step ${steps.indexOf(current) + 1} of ${steps.length} · ${current.label}`
          : `${finished} of ${steps.length} steps finished`
  return (
    <div className="card progress-head">
      <div className="progress-line">
        <span className="strong">{head}</span>
        {counted && current && <span className="muted">{stepCounts(current)}</span>}
      </div>
      {counted && current ? (
        <Bar value={current.done ?? 0} max={current.total ?? 0} tone="accent" />
      ) : (
        <Bar value={finished} max={steps.length || 1} tone="accent" />
      )}
    </div>
  )
}

const MODE_LABEL: Record<string, string> = { none: 'no context', retrieved: 'retrieved context', gold: 'gold context' }

function LevelResults(props: { results: RunResults; running: boolean }) {
  const r = props.results
  const columns = r.models.flatMap((m) =>
    r.modes
      .filter((mode) => r.cells.some((c) => c.model === m.model && c.mode === mode && c.tally.results > 0))
      .map((mode) => ({ model: m.model, mode })),
  )
  const levels = LEVELS.map((lv) => r.levels.find((l) => l.level === lv)).filter((l) => l !== undefined)
  return (
    <Card
      title={props.running ? 'Results so far' : 'Results'}
      sub="Passed of evaluated answers, per level, model and mode; never averaged"
      flush
    >
      {columns.length === 0 ? (
        <p className="muted pad">No answers evaluated yet.</p>
      ) : (
        <div className="table-scroll">
          <table className="table">
            <thead>
              <tr>
                <th>Level</th>
                {columns.map((c) => (
                  <th key={`${c.model}|${c.mode}`} className="num">
                    <span className="mono">{c.model}</span>
                    <div>{MODE_LABEL[c.mode]}</div>
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {levels.map((l) => (
                <tr key={l.level}>
                  <td className="strong">{l.level}</td>
                  {l.availability !== 'available' ? (
                    <td colSpan={columns.length} className="small muted">
                      {l.reason ?? l.availability}
                    </td>
                  ) : (
                    columns.map((c) => {
                      const t = r.cells.find((x) => x.level === l.level && x.model === c.model && x.mode === c.mode)?.tally
                      return (
                        <td key={`${c.model}|${c.mode}`} className="num">
                          {!t || t.results === 0 ? (
                            <span className="muted">{props.running ? 'waiting' : '–'}</span>
                          ) : (
                            <>
                              <span className="strong" title={t.categories.unclear ? 'some L2 answers are unclear (no LLM judge yet), so this is a lower bound' : undefined}>
                                {t.categories.unclear ? '≥ ' : ''}
                                {pct(t.success_rate)}
                              </span>{' '}
                              <span className="muted small">
                                {num(t.passed)}/{num(t.evaluated)}
                              </span>
                            </>
                          )}
                        </td>
                      )
                    })
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  )
}

/** Answers so far: the models step's count, or -1 before any model was asked. */
function answered(p: RunProgress | null): number {
  const step = p?.steps.find((s) => s.id === 'models')
  if (!step || step.status === 'pending' || step.status === 'skipped') return -1
  return step.done ?? 0
}

export function Progress(props: { runId: string }) {
  const { runId } = props
  const [progress, setProgress] = useState<RunProgress | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [results, setResults] = useState<RunResults | null>(null)
  const count = answered(progress)
  const ended = progress?.status === 'done' || progress?.status === 'error'

  const asked = count >= 0
  const latest = useRef(count)
  useEffect(() => {
    latest.current = count
  }, [count])

  // the results so far: the next request starts 15 s after the last one ended, and only asks when
  // there are new answers; once more when the run ends
  useEffect(() => {
    if (!asked) return
    let live = true
    let timer: number | undefined
    let loadedAt = -1 // the answer count of the last loaded results
    const next = () => {
      if (live && !ended) timer = window.setTimeout(load, RESULTS_MS)
    }
    const load = () => {
      const now = latest.current
      if (now === loadedAt) return next()
      getResults(runId)
        .then(
          (loaded) => {
            if (!live || loaded.sample) return
            setResults(loaded.data)
            loadedAt = now
          },
          () => undefined, // no results stored yet, or a passing outage: the next round retries
        )
        .then(next)
    }
    load()
    return () => {
      live = false
      window.clearTimeout(timer)
    }
  }, [runId, asked, ended])

  useEffect(() => {
    let live = true
    let timer: number | undefined
    const load = () => {
      getProgress(runId).then(
        (p) => {
          if (!live) return
          setProgress(p)
          setError(null)
          if (p.status === 'queued' || p.status === 'running') timer = window.setTimeout(load, POLL_MS)
        },
        (e: unknown) => {
          if (!live) return
          setError(e)
          // a passing outage: keep trying; an unknown run: stop
          if (!(e instanceof NotFoundError)) timer = window.setTimeout(load, POLL_MS * 3)
        },
      )
    }
    load()
    return () => {
      live = false
      window.clearTimeout(timer)
    }
  }, [runId])

  if (!progress) {
    if (error instanceof NotFoundError)
      return (
        <Message title="Run not found">
          <p className="muted">
            No hosted run <code>{runId}</code>. Runs from the CLI have no progress: <a href={runHref(runId)}>open the dashboard</a>.
          </p>
        </Message>
      )
    if (error)
      return (
        <Message title="Could not load the progress">
          <p className="muted">{error instanceof Error ? error.message : String(error)}. Retrying…</p>
        </Message>
      )
    return <p className="muted">Loading progress…</p>
  }

  const gone = error instanceof NotFoundError // polling stopped
  return (
    <>
      <div className="page-head">
        <h1>
          {ended ? 'Run' : 'Analysing'} <span className="mono">{runId}</span>{' '}
          <Pill tone={RUN_TONE[progress.status]}>{progress.status}</Pill>
        </h1>
        <p className="muted">
          {progress.started_at ? `started ${formatDate(progress.started_at)}` : 'queued'}
          {progress.finished_at && ` · finished ${formatDate(progress.finished_at)}`}
          {!ended && !gone && ' · updates every few seconds'}
          {gone ? ' · the run no longer exists, updates stopped' : error != null && ' · connection lost, retrying'}
        </p>
      </div>
      {progress.status === 'error' && progress.error && (
        <div className="banner bad">{progress.error}</div>
      )}
      {progress.status === 'done' && (
        <div className="banner ok">
          Finished. <a href={runHref(runId)}>Open the dashboard</a> · <a href={runHref(runId, 'results')}>Results</a>
        </div>
      )}
      <Overall progress={progress} />
      <div className="grid-2 progress-grid">
        <Pipeline steps={progress.steps} />
        <Activity steps={progress.steps} />
      </div>
      {results && (
        <div className="stack-top">
          <LevelResults results={results} running={!ended} />
        </div>
      )}
    </>
  )
}
