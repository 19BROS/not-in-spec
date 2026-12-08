import { useEffect, useState } from 'react'
import { formatDate, num, pct, short, type Tone } from '../format'
import {
  LEVELS,
  type Availability,
  type Cell,
  type ItemInfo,
  type Level,
  type Mode,
  type Result,
  type RunResults,
  type Tally,
} from '../types'
import { Bar, Card, Pill } from '../ui'
import { CostCard } from './Cost'
import { ScoreCard } from './Score'

// Results of one run (design screen 3 "Dashboard" and 4 "Test item", docs/design/README.md).
// Every number belongs to one level, one model and one mode: tiles, categories, sections and items
// follow the model and mode selector, and the matrix shows each combination in its own cell.
// Levels, models and modes are never averaged, and there is no overall score (SPEC §1.1).

const AVAILABILITY_LABEL: Record<Availability, string> = {
  available: 'available',
  'not-implemented': 'not built yet',
  'no-items': 'no items',
  skipped: 'skipped',
  failed: 'failed',
  'out-of-scope': 'out of scope',
}

const MODE_LABEL: Record<Mode, string> = { none: 'no context', retrieved: 'retrieved context', gold: 'gold context' }

function sameCell(c: { level: Level; model: string; mode: Mode }, level: Level, model: string, mode: Mode) {
  return c.level === level && c.model === model && c.mode === mode
}

function rateTone(rate: number | null): Tone {
  if (rate == null) return 'muted'
  return rate >= 0.8 ? 'ok' : rate >= 0.5 ? 'warn' : 'bad'
}

// L2 has no LLM judge yet: a claim the NLI model finds neither supported nor contradicted is
// `unclear` (#100), evaluated with score 0. Some of those may be right, so while any result is
// unclear the success rate is a lower bound and says so.
function unclear(t: Tally): number {
  return t.categories.unclear ?? 0
}

/** The success rate, with "≥" when unclear results make it a lower bound. */
function rate(t: Tally): string {
  return `${unclear(t) > 0 && t.success_rate != null ? '≥ ' : ''}${pct(t.success_rate)}`
}

/** The rate if every unclear result were right: the upper bound. Equal to the rate without unclear. */
function upperRate(t: Tally): number | null {
  return t.evaluated > 0 ? (t.passed + unclear(t)) / t.evaluated : t.success_rate
}

/** The rate's color, neutral while the unclear results could still move it to another color. */
function tallyTone(t: Tally): Tone {
  const low = rateTone(t.success_rate)
  return low === rateTone(upperRate(t)) ? low : 'muted'
}

const UNCLEAR_NOTE = 'counted as not passed until there is an LLM judge, so the rate is a lower bound'

/** The most common failure category of a group, or null when nothing failed. Unclear is not a failure. */
function topFailure(t: Tally): string | null {
  const failed = Object.entries(t.categories).filter(([c]) => c !== 'success' && c !== 'unclear')
  if (failed.length === 0) return null
  return failed.sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))[0][0]
}

/** An evaluated answer that surely failed. Unclear (L2, no judge yet) is not counted as failed. */
function isFailure(r: Result): boolean {
  return r.status === 'evaluated' && r.category !== 'success' && r.category !== 'unclear'
}

/** The items with at least one failed answer of this model in this mode. */
function failedItems(run: RunResults, model: string, mode: Mode): Set<string> {
  return new Set(run.results.filter((r) => r.model === model && r.mode === mode && isFailure(r)).map((r) => r.item_id))
}

/** An L2 item about the project as a whole: its symbol is the project's name, not an API path (#193). */
function aboutProject(run: RunResults, item: ItemInfo): boolean {
  return item.level === 'L2' && item.parameter === null && item.symbol === run.project
}

export function Results(props: {
  results: RunResults
  /** the checked-in sample: not in the database, so it has no HTML report */
  sample?: boolean
  item?: string | null
  section?: string | null
  model?: string | null
  mode?: string | null
}) {
  const run = props.results
  const firstModel = run.models.find((m) => m.state === 'done') ?? run.models[0]
  // ?model=…&mode=… (links from the PR comment and the HTML report) pick them when the run has them
  const linkedModel = run.models.find((m) => m.model === props.model)?.model
  const linkedMode = run.modes.find((m) => m === props.mode)
  const [model, setModel] = useState(linkedModel ?? firstModel?.model ?? '')
  const [mode, setMode] = useState<Mode>(linkedMode ?? (run.modes.includes('gold') ? 'gold' : (run.modes[0] ?? 'gold')))
  const [level, setLevel] = useState<Level | 'all'>('all')
  // the items table can be narrowed to one section (chunk) and to failed items, from "Worst sections"
  // ?section=<chunk id> opens with that section's items; with ?mode= too (the PR comment and the
  // report link a section that failed for one model and mode) only the failed ones
  const [section, setSection] = useState<string | null>(props.section ?? null)
  const [failedOnly, setFailedOnly] = useState(props.section != null && linkedMode !== undefined)
  const failed = failedItems(run, model, mode)

  useEffect(() => {
    // opened from a link to one section: show its items, not the top of the page
    if (props.section) document.getElementById('test-items')?.scrollIntoView({ block: 'start' })
  }, [props.section])

  function showSection(chunkId: string, lv: Level | 'all', onlyFailed: boolean) {
    setSection(chunkId)
    setLevel(lv)
    setFailedOnly(onlyFailed)
    document.getElementById('test-items')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }
  // #/runs/<id>/results?item=<item id> opens that item's detail (a link to share)
  const [itemId, setItemId] = useState<string | null>(props.item ?? null)

  const blocked = run.models.filter((m) => m.state !== 'done')
  const meta = [
    formatDate(run.created_at),
    `modes: ${run.modes.map((m) => MODE_LABEL[m]).join(', ')}`,
    `notinspec ${run.tool_version}`,
  ]
  const item = itemId ? run.items.find((i) => i.id === itemId) : undefined

  return (
    <>
      <div className="page-head">
        <h1>{run.project} results</h1>
        <p className="muted">
          {meta.join(' · ')}
          {!props.sample && (
            <>
              {' · '}
              <a href={`/api/runs/${encodeURIComponent(run.run_id)}/report.html`} target="_blank" rel="noreferrer">
                HTML report
              </a>
            </>
          )}
        </p>
      </div>

      {/* a PR run's docs score first, as in the PR comment; the sample is not in the database */}
      {!props.sample && <ScoreCard runId={run.run_id} />}

      {blocked.map((m) => (
        <div key={m.model} className="banner warn">
          <span className="mono">{m.model}</span> {m.state === 'stopped' ? 'stopped' : 'unavailable'}
          {m.reason ? `: ${m.reason}` : ''}. Its numbers cover only what it answered before.
        </div>
      ))}

      {run.models.length === 0 ? (
        <Card title="No models">
          <p className="muted">This run asked no model yet.</p>
        </Card>
      ) : (
        <>
          <div className="selector card">
            <label>
              <span className="label">Model</span>
              <select value={model} onChange={(e) => setModel(e.target.value)}>
                {run.models.map((m) => (
                  <option key={m.model} value={m.model}>
                    {m.model}
                    {m.state !== 'done' ? ` (${m.state})` : ''}
                  </option>
                ))}
              </select>
            </label>
            <div>
              <span className="label">Mode</span>
              <div className="segmented" role="group" aria-label="Mode">
                {run.modes.map((m) => (
                  <button key={m} type="button" className={m === mode ? 'active' : ''} onClick={() => setMode(m)}>
                    {MODE_LABEL[m]}
                  </button>
                ))}
              </div>
            </div>
            <p className="small muted grow">
              Tiles, categories, sections and items below show <span className="mono">{model}</span> with{' '}
              {MODE_LABEL[mode]}.
            </p>
          </div>

          <LevelTiles run={run} model={model} mode={mode} />

          <div className="stack-gap">
            <Matrix run={run} />
          </div>

          <div className="grid-2 wide-left">
            <Sections
              run={run}
              model={model}
              mode={mode}
              failed={failed}
              onSection={(chunkId, lv) => showSection(chunkId, lv, true)}
            />
            <Categories run={run} model={model} mode={mode} />
          </div>

          <div id="test-items" className={item ? 'split' : undefined}>
            <Items
              run={run}
              model={model}
              mode={mode}
              level={level}
              onLevel={setLevel}
              section={section}
              onClearSection={() => setSection(null)}
              failed={failed}
              failedOnly={failedOnly}
              onFailedOnly={setFailedOnly}
              selected={itemId}
              onSelect={setItemId}
            />
            {item && (
              <ItemDetail
                run={run}
                item={item}
                model={model}
                mode={mode}
                onSection={() => showSection(item.chunk_id, 'all', false)}
                onClose={() => setItemId(null)}
              />
            )}
          </div>
        </>
      )}

      {/* the checked-in sample is not in the database, so it has no cost */}
      {!props.sample && (
        <div className="stack-gap">
          <CostCard runId={run.run_id} />
        </div>
      )}
    </>
  )
}

function LevelTiles(props: { run: RunResults; model: string; mode: Mode }) {
  const { run, model, mode } = props
  return (
    <div className="level-tiles">
      {LEVELS.map((lv) => {
        const state = run.levels.find((l) => l.level === lv)
        if (!state || state.availability !== 'available') {
          return (
            <div key={lv} className="card level-tile off">
              <div className="label">{lv}</div>
              <div className="level-off">{AVAILABILITY_LABEL[state?.availability ?? 'not-implemented']}</div>
              <div className="small muted">{state?.reason ?? 'not in this run'}</div>
            </div>
          )
        }
        const cell = run.cells.find((c) => sameCell(c, lv, model, mode))
        const t = cell?.tally
        if (!t || t.results === 0) {
          return (
            <div key={lv} className="card level-tile off">
              <div className="label">{lv}</div>
              <div className="level-off">no results</div>
              <div className="small muted">for this model and mode</div>
            </div>
          )
        }
        return (
          <div key={lv} className="card level-tile">
            <div className="label">{lv}</div>
            <div className={`stat-value tone-text-${tallyTone(t)}`}>{rate(t)}</div>
            <div className="small muted">
              {num(t.passed)} of {num(t.evaluated)} evaluated passed
            </div>
            {unclear(t) > 0 && (
              <div className="small tone-text-warn" title={UNCLEAR_NOTE}>
                {num(unclear(t))} unclear (no LLM judge yet)
              </div>
            )}
            <Bar value={t.passed} max={t.evaluated} tone={tallyTone(t)} />
            {t.mean_score != null && t.mean_score !== t.success_rate && (
              <div className="small muted">mean score {t.mean_score.toFixed(2)} (partial credit)</div>
            )}
            {(t.no_answer > 0 || t.not_evaluated > 0) && (
              <div className="small muted">
                {t.no_answer > 0 && `${num(t.no_answer)} no answer`}
                {t.no_answer > 0 && t.not_evaluated > 0 && ' · '}
                {t.not_evaluated > 0 && `${num(t.not_evaluated)} not evaluated`}
              </div>
            )}
          </div>
        )
      })}
    </div>
  )
}

function CellValue(props: { cell: Cell | undefined }) {
  const t = props.cell?.tally
  if (!t || t.results === 0) return <span className="muted">–</span>
  return (
    <span
      title={`${t.passed} of ${t.evaluated} evaluated passed; ${unclear(t) > 0 ? `${unclear(t)} unclear, ${UNCLEAR_NOTE}; ` : ''}${t.no_answer} no answer; ${t.not_evaluated} not evaluated`}
    >
      <span className={`strong tone-text-${tallyTone(t)}`}>{rate(t)}</span>{' '}
      <span className="muted small">
        {num(t.passed)}/{num(t.evaluated)}
      </span>
      {unclear(t) > 0 && <div className="small tone-text-warn">{num(unclear(t))} unclear</div>}
      {t.no_answer > 0 && <div className="small tone-text-warn">+{num(t.no_answer)} no answer</div>}
    </span>
  )
}

function Matrix(props: { run: RunResults }) {
  const { run } = props
  const columns = run.models.flatMap((m) => run.modes.map((mode) => ({ model: m.model, mode })))
  const levels = LEVELS.filter((lv) => run.levels.some((l) => l.level === lv && l.availability === 'available'))
  return (
    <Card title="Level × model × mode" sub="Success rate of evaluated results; each cell on its own" flush>
      <div className="table-scroll">
        <table className="table">
          <thead>
            <tr>
              <th>Level</th>
              {columns.map((c) => (
                <th key={`${c.model}|${c.mode}`} className="num">
                  <div className="mono small">{c.model}</div>
                  <div className="muted small">{MODE_LABEL[c.mode]}</div>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {levels.map((lv) => (
              <tr key={lv}>
                <td className="strong">{lv}</td>
                {columns.map((c) => (
                  <td key={`${c.model}|${c.mode}`} className="num">
                    <CellValue cell={run.cells.find((x) => sameCell(x, lv, c.model, c.mode))} />
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  )
}

function Categories(props: { run: RunResults; model: string; mode: Mode }) {
  const { run, model, mode } = props
  const cells = LEVELS.map((lv) => run.cells.find((c) => sameCell(c, lv, model, mode))).filter(
    (c): c is Cell => !!c && c.tally.evaluated > 0,
  )
  return (
    <Card title="Result categories" sub="Evaluated results per level, for the selected model and mode">
      {cells.length === 0 ? (
        <p className="muted">Nothing evaluated for this model and mode.</p>
      ) : (
        cells.map((c) => (
          <div key={c.level} className="extractor">
            <div className="extractor-head">
              <span className="strong">{c.level}</span>
              <span className="muted small">{num(c.tally.evaluated)} evaluated</span>
            </div>
            {Object.entries(c.tally.categories).map(([cat, n]) => (
              <div key={cat} className="bar-row static">
                <span className="bar-label">{cat}</span>
                <Bar value={n ?? 0} max={c.tally.evaluated} tone={cat === 'success' ? 'ok' : cat === 'unclear' ? 'warn' : 'bad'} />
                <span className="bar-count">{num(n)}</span>
              </div>
            ))}
          </div>
        ))
      )}
    </Card>
  )
}

function Sections(props: {
  run: RunResults
  model: string
  mode: Mode
  failed: Set<string>
  onSection: (chunkId: string, level: Level) => void
}) {
  const { run, model, mode } = props
  // failed items per section and level: an item fails when any of its answers surely failed
  const failedCount = new Map<string, number>()
  for (const i of run.items) {
    if (!props.failed.has(i.id)) continue
    const key = `${i.chunk_id}|${i.level}`
    failedCount.set(key, (failedCount.get(key) ?? 0) + 1)
  }
  const failedIn = (s: { chunk_id: string; level: Level }) => failedCount.get(`${s.chunk_id}|${s.level}`) ?? 0
  const rows = run.sections
    .filter((s) => s.model === model && s.mode === mode && s.tally.evaluated > 0)
    // ranked within a level, never across: L0 yes/no at 50 % is chance, L3 at 50 % is not.
    // Highest level first, as the design ranks by L3. Within a level by the number of failed
    // items, then by the upper bound, so a section with only unclear results does not rank
    // above one that surely failed.
    .sort(
      (a, b) =>
        LEVELS.indexOf(b.level) - LEVELS.indexOf(a.level) ||
        failedIn(b) - failedIn(a) ||
        (upperRate(a.tally) ?? 2) - (upperRate(b.tally) ?? 2) ||
        (a.tally.success_rate ?? 2) - (b.tally.success_rate ?? 2) ||
        a.breadcrumb.localeCompare(b.breadcrumb),
    )
  return (
    <Card
      title="Worst sections first"
      sub="Per level (L3 first), most failed items first, for the selected model and mode. Open a section to see its failed items."
      flush
    >
      {rows.length === 0 ? (
        <p className="muted pad">No evaluated results for this model and mode.</p>
      ) : (
        <table className="table">
          <thead>
            <tr>
              <th>Section</th>
              <th>Level</th>
              <th className="num" title="Items with at least one failed answer">Failed</th>
              <th className="num">Success</th>
              <th className="num">Passed</th>
              <th title="Most common failure">Top failure</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((s) => (
              <tr
                key={`${s.chunk_id}|${s.level}`}
                className="clickable"
                tabIndex={0}
                title="Show the failed items of this section"
                onClick={() => props.onSection(s.chunk_id, s.level)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault()
                    props.onSection(s.chunk_id, s.level)
                  }
                }}
              >
                <td>
                  <div>{s.breadcrumb}</div>
                  <div className="mono small muted">{s.source}</div>
                </td>
                <td>{s.level}</td>
                <td className="num">
                  {failedIn(s) > 0 ? (
                    <span className="strong tone-text-bad">{num(failedIn(s))}</span>
                  ) : (
                    <span className="muted">0</span>
                  )}
                </td>
                <td className="num">
                  <span className={`strong tone-text-${tallyTone(s.tally)}`}>{rate(s.tally)}</span>
                </td>
                <td className="num">
                  {num(s.tally.passed)}/{num(s.tally.evaluated)}
                  {unclear(s.tally) > 0 && (
                    <div className="small tone-text-warn" title={UNCLEAR_NOTE}>
                      {num(unclear(s.tally))} unclear
                    </div>
                  )}
                </td>
                <td>{topFailure(s.tally) ?? <span className="muted">–</span>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Card>
  )
}

function outcome(r: Result | undefined): { tone: Tone; label: string } {
  if (!r) return { tone: 'muted', label: 'not asked' }
  if (r.status === 'no-answer') return { tone: 'warn', label: 'no answer' }
  if (r.status === 'not-evaluated') return { tone: 'muted', label: 'not evaluated' }
  if (r.category === 'success') return { tone: 'ok', label: 'passed' }
  if (r.category === 'unclear') return { tone: 'warn', label: 'unclear' } // L2: NLI neutral, not a failure
  return { tone: 'bad', label: r.category ?? 'failed' }
}

function resultsOf(run: RunResults, item: ItemInfo, model: string, mode: Mode): Result[] {
  return run.results
    .filter((r) => r.item_id === item.id && r.model === model && r.mode === mode)
    .sort((a, b) => a.paraphrase - b.paraphrase || a.repeat - b.repeat)
}

function Items(props: {
  run: RunResults
  model: string
  mode: Mode
  level: Level | 'all'
  onLevel: (l: Level | 'all') => void
  section: string | null
  onClearSection: () => void
  failed: Set<string>
  failedOnly: boolean
  onFailedOnly: (on: boolean) => void
  selected: string | null
  onSelect: (id: string) => void
}) {
  const { run, model, mode, level, section, failedOnly } = props
  const levels = LEVELS.filter((lv) => run.items.some((i) => i.level === lv))
  const items = run.items
    .filter((i) => level === 'all' || i.level === level)
    .filter((i) => section === null || i.chunk_id === section)
    .filter((i) => !failedOnly || props.failed.has(i.id))
    .sort((a, b) => LEVELS.indexOf(a.level) - LEVELS.indexOf(b.level) || a.breadcrumb.localeCompare(b.breadcrumb))
  const sectionInfo = section === null ? undefined : run.items.find((i) => i.chunk_id === section)
  return (
    <Card
      title="Test items"
      sub={`${num(items.length)} items · answers of ${model}, ${MODE_LABEL[mode]}`}
      action={
        <div className="filters">
          <div className="segmented small" role="group" aria-label="Result">
            <button type="button" className={failedOnly ? '' : 'active'} onClick={() => props.onFailedOnly(false)}>
              All results
            </button>
            <button type="button" className={failedOnly ? 'active' : ''} onClick={() => props.onFailedOnly(true)}>
              Failed only
            </button>
          </div>
          <div className="segmented small" role="group" aria-label="Level">
            {(['all', ...levels] as const).map((lv) => (
              <button key={lv} type="button" className={lv === level ? 'active' : ''} onClick={() => props.onLevel(lv)}>
                {lv === 'all' ? 'All' : lv}
              </button>
            ))}
          </div>
        </div>
      }
      flush
    >
      {section !== null && (
        <div className="filter-note">
          <span className="small">
            Section <span className="strong">{sectionInfo?.breadcrumb ?? section}</span>
            {sectionInfo && <span className="mono muted"> · {sectionInfo.source}</span>}
          </span>
          <button type="button" className="link-button small" onClick={props.onClearSection}>
            show all sections ✕
          </button>
        </div>
      )}
      {items.length === 0 && (
        <p className="muted pad">
          {failedOnly ? 'No failed items for this model and mode with these filters.' : 'No items with these filters.'}
        </p>
      )}
      <table className="table">
        <thead>
          <tr>
            <th>Level</th>
            <th>Task</th>
            <th>Section</th>
            <th>Result</th>
          </tr>
        </thead>
        <tbody>
          {items.map((i) => {
            const rs = resultsOf(run, i, model, mode)
            const o = outcome(rs[0])
            return (
              <tr
                key={i.id}
                className={`clickable${props.selected === i.id ? ' selected' : ''}`}
                tabIndex={0}
                onClick={() => props.onSelect(i.id)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault()
                    props.onSelect(i.id)
                  }
                }}
              >
                <td>
                  <div className="strong">{i.level}</div>
                  <div className="small muted">{i.kind}</div>
                </td>
                <td>{i.task}</td>
                <td className="small">{i.breadcrumb}</td>
                <td>
                  <Pill tone={o.tone}>{o.label}</Pill>
                  {rs.length > 1 && <div className="small muted">+{rs.length - 1} more</div>}
                </td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </Card>
  )
}

function ItemDetail(props: {
  run: RunResults
  item: ItemInfo
  model: string
  mode: Mode
  onSection: () => void
  onClose: () => void
}) {
  const { item } = props
  const rs = resultsOf(props.run, item, props.model, props.mode)
  return (
    <section className="card detail">
      <div className="card-head">
        <div>
          <h2 className="card-title">
            {item.level} · {item.kind}
          </h2>
          <p className="card-sub">
            <button
              type="button"
              className="inline-link"
              onClick={props.onSection}
              title="Show every item of this section"
            >
              {item.breadcrumb}
            </button>{' '}
            · <span className="mono">{item.source}</span>
          </p>
        </div>
        <button type="button" className="link-button" onClick={props.onClose} aria-label="Close">
          ✕
        </button>
      </div>
      <div className="card-body">
        <h3 className="label">Task (written by an LLM)</h3>
        <p className="claim-big">{item.task}</p>
        {item.paraphrases.length > 0 && (
          <ul className="plain-list small muted">
            {item.paraphrases.map((p, i) => (
              <li key={i}>
                paraphrase {i + 1}: {p}
              </li>
            ))}
          </ul>
        )}
        {item.options.length > 0 && rs.every((r) => !r.option_order) && (
          <ul className="plain-list small">
            {item.options.map((o) => (
              <li key={o.id} className="mono">
                {o.text}
              </li>
            ))}
          </ul>
        )}

        <h3 className="label">Reference (computed by code)</h3>
        <pre className="code">{item.reference}</pre>
        {aboutProject(props.run, item) && <p className="small muted">about the project</p>}
        {item.symbol && !aboutProject(props.run, item) && (
          <p className="small muted">
            subject <span className="mono">{item.symbol}</span>
            {item.parameter && (
              <>
                {' '}
                · parameter <span className="mono">{item.parameter}</span>
              </>
            )}
          </p>
        )}

        <h3 className="label">
          Answer of <span className="mono">{props.model}</span>, {MODE_LABEL[props.mode]}
        </h3>
        {rs.length === 0 && <p className="muted">This model was not asked this item in this mode.</p>}
        {rs.map((r) => {
          const o = outcome(r)
          const { diagnosis, ...evaluationDetail } = r.detail
          const explanation =
            typeof diagnosis === 'object' &&
            diagnosis !== null &&
            'explanation' in diagnosis &&
            typeof diagnosis.explanation === 'string'
              ? diagnosis.explanation
              : null
          return (
            <div key={`${r.paraphrase}|${r.repeat}`} className="answer">
              <div className="detail-status">
                <Pill tone={o.tone}>{o.label}</Pill>
                {r.score != null && <span className="small muted">score {r.score.toFixed(2)}</span>}
                {(r.paraphrase > 0 || r.repeat > 0) && (
                  <span className="small muted">
                    paraphrase {r.paraphrase} · repeat {r.repeat}
                  </span>
                )}
                {r.deprecated_kind && <Pill tone="warn">{r.deprecated_kind} API</Pill>}
              </div>
              {r.option_order && <Lettered item={item} order={r.option_order} />}
              {r.answer === '' ? (
                <p className="small muted">(empty answer: the model answered without text; see the raw response)</p>
              ) : r.answer != null ? (
                <pre className="code">{r.answer}</pre>
              ) : null}
              {r.reason && <p className="small">{r.reason}</p>}
              {explanation && (
                <>
                  <h3 className="label">Diagnosis</h3>
                  <p className="small">{explanation}</p>
                </>
              )}
              {Object.keys(evaluationDetail).length > 0 && (
                <>
                  <h3 className="label">What the evaluator found</h3>
                  <pre className="code small">{JSON.stringify(evaluationDetail, null, 2)}</pre>
                </>
              )}
              <p className="small muted">
                {[
                  r.evaluator && `evaluator ${r.evaluator} v${r.evaluator_version ?? '?'}`,
                  r.tokens_in != null && `${num(r.tokens_in)} tokens in, ${num(r.tokens_out)} out`,
                  r.call && `prompt ${short(r.call, 8)}`,
                ]
                  .filter(Boolean)
                  .join(' · ')}
              </p>
            </div>
          )
        })}
      </div>
    </section>
  )
}

/** The options as this result showed them: letters in its order, with their texts (the IDs are
 * internal, real L0 items use hashes). The correct one is marked. */
function Lettered(props: { item: ItemInfo; order: string[] }) {
  return (
    <ol className="plain-list small lettered">
      {props.order.map((id, i) => {
        const text = props.item.options.find((o) => o.id === id)?.text ?? `unknown option ${short(id, 8)}`
        // the reference is the correct option's text, maybe with a version suffix
        const ref = props.item.reference
        const correct = ref === text || ref.startsWith(`${text} `)
        return (
          <li key={id}>
            <span className="strong">{String.fromCharCode(65 + i)}</span> <span className="mono">{text}</span>
            {correct && <span className="tone-text-ok"> ✓ correct</span>}
          </li>
        )
      })}
    </ol>
  )
}
