import { useEffect, useLayoutEffect, useRef, useState, type PointerEvent, type ReactNode, type RefObject } from 'react'
import { NotFoundError, getScoreHistory } from '../api'
import { formatDate, runHref, short, signed, type Tone } from '../format'
import type { HistoryPoint, ModelHistory, ScoreHistory } from '../types'
import { Card, Message, Pill } from '../ui'

// A project over time (design screen 6, docs/SCORING_PLAN.md §7–§9), from
// GET /api/projects/<slug>/score-history: the docs index per model and combined on the main runs
// that touched items, the PR scores with the CUSUM of their Z, and each model's state. Every number
// is what the API sent (notinspec.db.reads.score_history): the web computes no index, score or
// CUSUM, it only draws them. Each chart has a table of the same values below it.

// categorical slots in fixed order (dataviz reference palette, light); a model keeps its slot by its
// place in `models`, so a filter or a retired model never repaints the others
const SERIES = ['#257de0', '#f47230', '#00b894', '#f2a600', '#ee7fac', '#008a17', '#6a4ce2', '#ec4647']
const COMBINED = 'var(--fg)'
const COMBINED_NAME = 'combined'

const STATE_TONE: Record<ModelHistory['state'], Tone> = { calibrating: 'info', active: 'ok', retired: 'muted' }
const STATE_TEXT: Record<ModelHistory['state'], string> = {
  calibrating: 'in the score, uncalibrated (base mode)',
  active: 'in the score, calibrated against its own history',
  retired: 'not in the score',
}
const KIND_LABEL: Record<HistoryPoint['kind'], string> = { 'main-step': 'main run', pr: 'PR' }

export function History(props: { project: string }) {
  const [loaded, setLoaded] = useState<{ project: string; history?: ScoreHistory; error?: unknown } | null>(null)

  useEffect(() => {
    let live = true
    getScoreHistory(props.project).then(
      (history) => live && setLoaded({ project: props.project, history }),
      (error: unknown) => live && setLoaded({ project: props.project, error }),
    )
    return () => {
      live = false
    }
  }, [props.project])

  const current = loaded?.project === props.project ? loaded : null
  if (!current) return <p className="muted">Loading history…</p>
  if (!current.history)
    return (
      <Message title={current.error instanceof NotFoundError ? 'No history' : 'Could not load the history'}>
        <p className="muted">
          {current.error instanceof NotFoundError ? (
            <>
              No project <code>{props.project}</code> in the database.
            </>
          ) : (
            <>{current.error instanceof Error ? current.error.message : String(current.error)}. Is the API running?</>
          )}{' '}
          <a href="#/">Back to runs</a>
        </p>
      </Message>
    )
  return <HistoryView history={current.history} />
}

function HistoryView(props: { history: ScoreHistory }) {
  const h = props.history
  const steps = h.points.filter((p) => p.kind === 'main-step')
  const prs = h.points.filter((p) => p.kind === 'pr')
  const color = (model: string) => SERIES[h.models.findIndex((m) => m.model === model) % SERIES.length]
  // models with an index on some main step, in the order of `models` (others after them)
  const indexed = [...new Set(steps.flatMap((p) => Object.keys(p.index)))].sort(
    (a, b) => rank(h.models, a) - rank(h.models, b),
  )
  const indexSeries: Series[] = [
    ...indexed.map((model) => ({
      name: model,
      color: h.models.some((m) => m.model === model) ? color(model) : 'var(--muted)',
      points: steps.flatMap((p) => (model in p.index ? [{ x: time(p.at), y: p.index[model] }] : [])),
    })),
    {
      name: COMBINED_NAME,
      color: COMBINED,
      wide: true,
      points: steps.flatMap((p) => (p.index_combined == null ? [] : [{ x: time(p.at), y: p.index_combined }])),
    },
  ]
  const scored = prs.filter((p) => p.score != null)
  const withCusum = prs.filter((p) => p.cusum != null)
  const alerts = prs.filter((p) => p.cusum_alert)

  return (
    <>
      <div className="page-head">
        <h1>{h.project} history</h1>
        <p className="muted">
          Calibration <span className="mono">{h.calibration}</span>:{' '}
          {h.calibration === 'off'
            ? 'every model is scored uncalibrated (base mode), however long its history.'
            : 'a model is calibrated against its own history once it has enough calibration steps.'}{' '}
          {steps.length} main {steps.length === 1 ? 'run' : 'runs'} that touched items, {prs.length} PR{' '}
          {prs.length === 1 ? 'run' : 'runs'}.
        </p>
      </div>

      {alerts.length > 0 && (
        <div className="banner warn">
          Slow drift: the CUSUM of the PRs' Z alerted {alerts.length === 1 ? 'once' : `${alerts.length} times`}, last
          on {formatDate(alerts[alerts.length - 1].at)} (<a href={runHref(alerts[alerts.length - 1].run_id)}>run</a>).
          It only warns.
        </div>
      )}

      <div className="stack-gap">
        <Card
          title="Docs index"
          sub="Per model and combined, 100 at the project's first scored main run; each point is a main run that touched items. A chained index: added or removed items and models never make it jump."
        >
          {steps.length === 0 ? (
            <p className="muted">No scored main run yet: the index starts at the first one.</p>
          ) : (
            <LineChart series={indexSeries} label="Docs index over time" format={(y) => y.toFixed(1)} lines />
          )}
        </Card>
      </div>

      <div className="grid-2">
        <Card title="PR docs scores" sub="0–100, 50 is a typical PR; each dot is a PR run's score">
          {scored.length === 0 ? (
            <p className="muted">No scored PR yet.</p>
          ) : (
            <LineChart
              series={[{ name: 'score', color: SERIES[0], points: scored.map((p) => ({ x: time(p.at), y: p.score! })) }]}
              label="PR docs scores over time"
              format={(y) => String(Math.round(y))}
              domain={[0, 100]}
            />
          )}
        </Card>
        <Card
          title="CUSUM of the PRs' Z"
          sub="Many small drops add up below 0 and alert; it only warns and never fails a build"
        >
          {withCusum.length === 0 ? (
            <p className="muted">No CUSUM yet: it starts with the first merged, scored PR.</p>
          ) : (
            <LineChart
              series={[
                {
                  name: 'CUSUM',
                  color: SERIES[0],
                  points: withCusum.map((p) => ({ x: time(p.at), y: p.cusum!, alert: p.cusum_alert })),
                },
              ]}
              label="CUSUM over time"
              format={(y) => signed(y, 2)}
              lines
              zero
            />
          )}
        </Card>
      </div>

      <div className="stack-gap">
        <Models history={h} color={color} />
      </div>

      <Points history={h} indexed={indexed} />
    </>
  )
}

function rank(models: ModelHistory[], model: string): number {
  const at = models.findIndex((m) => m.model === model)
  return at < 0 ? models.length : at
}

function time(iso: string): number {
  return new Date(iso).getTime()
}

function Models(props: { history: ScoreHistory; color: (model: string) => string }) {
  const h = props.history
  return (
    <Card title="Models" flush>
      {h.models.length === 0 ? (
        <p className="muted pad">No model has been scored on this project yet.</p>
      ) : (
        <table className="table">
          <caption>
            Each model's state on this project (calibration {h.calibration}). Calibrating: in the score, uncalibrated
            until it has enough calibration steps (main runs that touched its items) and calibration is on. Active:
            calibrated. Retired: no longer in the score. m and s: the median and spread of its PR effects in the
            calibration window.
          </caption>
          <thead>
            <tr>
              <th scope="col">Model</th>
              <th scope="col">State</th>
              <th scope="col" className="num">
                Calibration steps
              </th>
              <th scope="col" className="num">
                m
              </th>
              <th scope="col" className="num">
                s
              </th>
            </tr>
          </thead>
          <tbody>
            {h.models.map((m) => (
              <tr key={m.model}>
                <th scope="row" className="mono">
                  <span className="swatch" style={{ background: props.color(m.model) }} aria-hidden="true" />
                  {m.model}
                </th>
                <td>
                  <Pill tone={STATE_TONE[m.state]}>{m.state}</Pill>{' '}
                  <span className="small muted">{STATE_TEXT[m.state]}</span>
                </td>
                <td className="num">{m.steps}</td>
                <td className="num">{m.m == null ? '–' : signed(m.m, 3)}</td>
                <td className="num">{m.s == null ? '–' : m.s.toFixed(3)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Card>
  )
}

/** The text alternative of the charts: every point with its values, newest first. */
function Points(props: { history: ScoreHistory; indexed: string[] }) {
  const { history: h, indexed } = props
  const rows = [...h.points].reverse()
  return (
    <Card title="Runs in the history" flush>
      {rows.length === 0 ? (
        <p className="muted pad">No main run touched items and no PR was scored yet.</p>
      ) : (
        <div className="table-scroll">
          <table className="table">
            <caption>
              The values of the charts above, newest first. Main runs carry the docs index; PR runs carry their docs
              score, their combined Z and the CUSUM after them.
            </caption>
            <thead>
              <tr>
                <th scope="col">Date</th>
                <th scope="col">Run</th>
                <th scope="col">Trigger</th>
                <th scope="col">Commit</th>
                <th scope="col" className="num">
                  Index, combined
                </th>
                {indexed.map((m) => (
                  <th key={m} scope="col" className="num">
                    Index, <span className="mono">{m}</span>
                  </th>
                ))}
                <th scope="col" className="num">
                  Score
                </th>
                <th scope="col" className="num">
                  Z
                </th>
                <th scope="col" className="num">
                  CUSUM
                </th>
              </tr>
            </thead>
            <tbody>
              {rows.map((p) => (
                <tr key={`${p.kind}:${p.run_id}`}>
                  <td className="nowrap">{formatDate(p.at)}</td>
                  <th scope="row">
                    <a href={runHref(p.run_id)}>{KIND_LABEL[p.kind]}</a>
                  </th>
                  <td>{p.trigger}</td>
                  <td className="mono">{short(p.commit_sha ?? '')}</td>
                  <td className="num">{p.index_combined == null ? '–' : p.index_combined.toFixed(1)}</td>
                  {indexed.map((m) => (
                    <td key={m} className="num">
                      {m in p.index ? p.index[m].toFixed(1) : '–'}
                    </td>
                  ))}
                  <td className="num">{p.score ?? '–'}</td>
                  <td className="num">{p.z == null ? '–' : signed(p.z, 2)}</td>
                  <td className="num">
                    {p.cusum == null ? '–' : signed(p.cusum, 2)}
                    {p.cusum_alert && (
                      <>
                        {' '}
                        <Pill tone="warn">alert</Pill>
                      </>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  )
}

// --- a small time chart -------------------------------------------------------------------------

interface ChartPoint {
  x: number
  y: number
  alert?: boolean
}

interface Series {
  name: string
  color: string
  points: ChartPoint[]
  wide?: boolean
}

const HEIGHT = 220
const PAD = { top: 12, right: 92, bottom: 26, left: 44 }

function useWidth(): [RefObject<HTMLDivElement | null>, number] {
  const ref = useRef<HTMLDivElement | null>(null)
  const [width, setWidth] = useState(640)
  useLayoutEffect(() => {
    const el = ref.current
    if (!el) return
    const observer = new ResizeObserver(([entry]) => setWidth(Math.max(240, Math.floor(entry.contentRect.width))))
    observer.observe(el)
    return () => observer.disconnect()
  }, [])
  return [ref, width]
}

/** About `count` round ticks between lo and hi. */
function ticks(lo: number, hi: number, count: number): number[] {
  const raw = (hi - lo) / count || 1
  const power = 10 ** Math.floor(Math.log10(raw))
  const step = [1, 2, 5, 10].map((f) => f * power).find((s) => s >= raw) ?? raw
  const out = []
  for (let t = Math.ceil(lo / step) * step; t <= hi + step * 1e-9; t += step) out.push(Number(t.toFixed(10)))
  return out
}

function shortDate(ms: number): string {
  return new Date(ms).toLocaleDateString('en-GB', { day: 'numeric', month: 'short' })
}

/** A chart over time: one y-axis, lines (or dots only) per series, a legend for two or more
 *  series and a name at each line's end, a crosshair with the values under the pointer. Points with
 *  `alert` get a ring and a label. Drawing only: the values are the API's. */
function LineChart(props: {
  series: Series[]
  label: string
  format: (y: number) => string
  lines?: boolean
  domain?: [number, number]
  zero?: boolean
}) {
  const [ref, width] = useWidth()
  const [hover, setHover] = useState<number | null>(null)
  const series = props.series.filter((s) => s.points.length > 0)
  const all = series.flatMap((s) => s.points)
  const xs = [...new Set(all.map((p) => p.x))].sort((a, b) => a - b)
  let [lo, hi] = props.domain ?? [Math.min(...all.map((p) => p.y)), Math.max(...all.map((p) => p.y))]
  if (props.zero) hi = Math.max(hi, 0)
  if (!props.domain) {
    const margin = (hi - lo) * 0.1 || Math.max(1, Math.abs(hi) * 0.05)
    lo -= margin
    hi += props.zero && hi === 0 ? 0 : margin
  }
  const x0 = xs[0]
  const x1 = xs[xs.length - 1]
  const plotW = width - PAD.left - PAD.right
  const plotH = HEIGHT - PAD.top - PAD.bottom
  const sx = (x: number) => PAD.left + (x1 === x0 ? plotW / 2 : ((x - x0) / (x1 - x0)) * plotW)
  const sy = (y: number) => PAD.top + (hi === lo ? plotH / 2 : (1 - (y - lo) / (hi - lo)) * plotH)
  const yTicks = ticks(lo, hi, 4)
  const xTicks = xs.length <= 5 ? xs : [0, 1, 2, 3, 4].map((i) => xs[Math.round((i * (xs.length - 1)) / 4)])

  function onMove(e: PointerEvent<SVGSVGElement>) {
    const box = e.currentTarget.getBoundingClientRect()
    const px = ((e.clientX - box.left) / box.width) * width
    let best = xs[0]
    for (const x of xs) if (Math.abs(sx(x) - px) < Math.abs(sx(best) - px)) best = x
    setHover(best)
  }

  const hovered =
    hover == null
      ? []
      : series.flatMap((s) => s.points.filter((p) => p.x === hover).map((p) => ({ series: s, point: p })))
  const tipLeft = hover == null ? 0 : sx(hover)
  // the names at the lines' ends, moved apart so that two close lines keep readable names
  const labelY = new Map<string, number>()
  const ends = series
    .map((s) => ({ name: s.name, y: sy(s.points[s.points.length - 1].y) }))
    .sort((a, b) => a.y - b.y)
  for (let i = 0; i < ends.length; i++) {
    const y = i > 0 ? Math.max(ends[i].y, labelY.get(ends[i - 1].name)! + 13) : ends[i].y
    labelY.set(ends[i].name, y)
  }

  return (
    <div className="chart" ref={ref}>
      {series.length >= 2 && (
        <ul className="chart-legend" aria-hidden="true">
          {series.map((s) => (
            <li key={s.name}>
              <span className={`legend-line${s.wide ? ' wide' : ''}`} style={{ background: s.color }} />
              <span className={s.name === COMBINED_NAME ? 'strong' : 'mono'}>{s.name}</span>
            </li>
          ))}
        </ul>
      )}
      <svg
        width={width}
        height={HEIGHT}
        role="img"
        aria-label={`${props.label}; the values are in the table below.`}
        onPointerMove={onMove}
        onPointerLeave={() => setHover(null)}
      >
        {yTicks.map((t) => (
          <g key={t}>
            <line className="chart-grid" x1={PAD.left} x2={PAD.left + plotW} y1={sy(t)} y2={sy(t)} />
            <text className="chart-tick" x={PAD.left - 6} y={sy(t)} textAnchor="end" dominantBaseline="middle">
              {props.format(t)}
            </text>
          </g>
        ))}
        {props.zero && lo < 0 && hi >= 0 && (
          <line className="chart-zero" x1={PAD.left} x2={PAD.left + plotW} y1={sy(0)} y2={sy(0)} />
        )}
        {xTicks.map((x, i) => (
          <text
            key={`${x}:${i}`}
            className="chart-tick"
            x={sx(x)}
            y={HEIGHT - 8}
            textAnchor={xTicks.length > 1 && i === 0 ? 'start' : i === xTicks.length - 1 && xTicks.length > 1 ? 'end' : 'middle'}
          >
            {shortDate(x)}
          </text>
        ))}
        {hover != null && <line className="chart-cross" x1={sx(hover)} x2={sx(hover)} y1={PAD.top} y2={PAD.top + plotH} />}
        {series.map((s) => (
          <g key={s.name}>
            {props.lines && s.points.length > 1 && (
              <polyline
                fill="none"
                stroke={s.color}
                strokeWidth={s.wide ? 3 : 2}
                strokeLinejoin="round"
                strokeLinecap="round"
                points={s.points.map((p) => `${sx(p.x)},${sy(p.y)}`).join(' ')}
              />
            )}
            {s.points.map((p, i) =>
              props.lines && !p.alert && s.points.length > 1 && p.x !== hover ? null : (
                <circle
                  key={i}
                  cx={sx(p.x)}
                  cy={sy(p.y)}
                  r={p.alert ? 6 : 4}
                  fill={p.alert ? 'var(--bad)' : s.color}
                  stroke="var(--card)"
                  strokeWidth={2}
                />
              ),
            )}
            {s.points
              .filter((p) => p.alert)
              .map((p, i) => (
                <text key={`a${i}`} className="chart-label" x={sx(p.x)} y={sy(p.y) + 18} textAnchor="middle">
                  alert
                </text>
              ))}
            {props.lines && series.length >= 2 && series.length <= 4 && (
              <text
                className="chart-label"
                x={sx(s.points[s.points.length - 1].x) + 8}
                y={labelY.get(s.name)}
                dominantBaseline="middle"
              >
                {s.name}
              </text>
            )}
          </g>
        ))}
      </svg>
      {hover != null && hovered.length > 0 && (
        <div className="chart-tip" style={{ left: Math.min(tipLeft + 12, width - 180) }}>
          <div className="small muted">{formatDate(new Date(hover).toISOString())}</div>
          {hovered.map(({ series: s, point }) => (
            <TipRow key={s.name} color={s.color} name={series.length > 1 ? s.name : props.label.split(' over')[0]}>
              {props.format(point.y)}
              {point.alert ? ' · alert' : ''}
            </TipRow>
          ))}
        </div>
      )}
    </div>
  )
}

function TipRow(props: { color: string; name: string; children: ReactNode }) {
  return (
    <div className="tip-row">
      <span className="swatch" style={{ background: props.color }} />
      <span className="grow">{props.name}</span>
      <span className="strong">{props.children}</span>
    </div>
  )
}
