import { useEffect, useState } from 'react'
import { NotFoundError, getProgress } from '../api'
import { formatDate, num, runHref, type Tone } from '../format'
import type { ProgressStatus, ProgressStep, RunProgress, RunStatus } from '../types'
import { Bar, Card, Message, Pill } from '../ui'

// Run progress (design screen 2, docs/design/README.md): the steps of a hosted run while the
// worker goes, read from GET /api/runs/<id> (notinspec.db.progress, #121) and polled until the
// run is done or failed. Counts only, never a score.

const POLL_MS = 3000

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
          return (
            <li key={s.id} className={`step ${s.status}`}>
              <StepIcon status={s.status} />
              <div className="step-text">
                <div className="step-label">
                  {s.label}
                  {s.status !== 'done' && <Pill tone={STEP_TONE[s.status]}>{STEP_LABEL[s.status]}</Pill>}
                </div>
                {counts && s.status !== 'pending' && <div className="small muted">{counts}</div>}
                {s.retry_at && s.status === 'running' && (
                  <div className="small tone-text-warn">paused, the worker goes on at {until(s.retry_at)}</div>
                )}
                {s.detail && <div className="small muted">{s.detail}</div>}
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
  const current = steps.find((s) => s.status === 'running') ?? steps.find((s) => s.status === 'failed')
  const finished = steps.filter((s) => s.status === 'done' || s.status === 'skipped').length
  const counted = current?.total != null
  const head =
    progress.status === 'queued' || steps.length === 0
      ? 'Waiting for a worker'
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

export function Progress(props: { runId: string }) {
  const { runId } = props
  const [progress, setProgress] = useState<RunProgress | null>(null)
  const [error, setError] = useState<unknown>(null)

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

  const ended = progress.status === 'done' || progress.status === 'error'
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
          {!ended && ' · updates every few seconds'}
          {error != null && ' · connection lost, retrying'}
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
    </>
  )
}
