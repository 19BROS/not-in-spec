import {
  RESULTS_SCHEMA,
  RESULTS_SCHEMA_VERSION,
  type DemoRun,
  type Finding,
  type RunCost,
  type RunProgress,
  type RunResults,
  type RunSummary,
  type ScoreHistory,
} from './types'

// Runs come from the database first (GET /api/runs, /api/runs/<id>/run.json), then from the
// demo run folders (GET /api/demo/runs[/<id>]) while the database has none. If the API is
// unreachable, or the URL has ?fixture, the committed sample run is used and the screens show a
// "sample data" badge.

export interface Loaded<T> {
  data: T
  sample: boolean
}

export class NotFoundError extends Error {}

export function fixtureForced(): boolean {
  // in the query before the hash (/?fixture#/runs/...), so it survives hash navigation
  return new URLSearchParams(window.location.search).has('fixture')
}

let sampleRun: Promise<DemoRun> | null = null

function loadSample(): Promise<DemoRun> {
  // dynamic import keeps the sample out of the main bundle
  sampleRun ??= import('./fixtures/demo-run.sample.json').then((m) => m.default as unknown as DemoRun)
  return sampleRun
}

function summarize(run: DemoRun): RunSummary {
  const { id, project, created_at, commit, counts } = run
  return { id, project, created_at, commit, counts }
}

async function getJson<T>(url: string): Promise<T> {
  const r = await fetch(url, { headers: { Accept: 'application/json' } })
  if (r.status === 404) throw new NotFoundError(url)
  if (!r.ok) throw new Error(`${r.status} ${r.statusText}`)
  const type = r.headers.get('content-type') ?? ''
  if (!type.includes('json')) throw new Error(`not JSON: ${type}`)
  return (await r.json()) as T
}

export async function listRuns(): Promise<Loaded<RunSummary[]>> {
  if (!fixtureForced()) {
    try {
      const stored = await getJson<RunSummary[]>('/api/runs')
      if (stored.length > 0) return { data: stored, sample: false }
    } catch {
      // no database configured, or it is down: the demo folders below
    }
    try {
      return { data: await getJson<RunSummary[]>('/api/demo/runs'), sample: false }
    } catch {
      // API down or without the demo endpoints: fall back to the sample
    }
  }
  return { data: [summarize(await loadSample())], sample: true }
}

export async function getRun(id: string): Promise<Loaded<DemoRun>> {
  const sample = fixtureForced() ? await loadSample() : null
  if (sample) {
    if (sample.id !== id) throw new NotFoundError(id)
    return { data: sample, sample: true }
  }
  const path = encodeURIComponent(id)
  try {
    return { data: await getJson<DemoRun>(`/api/runs/${path}/run.json`), sample: false }
  } catch {
    // not in the database (or no database): the demo folders below
  }
  try {
    return { data: await getJson<DemoRun>(`/api/demo/runs/${path}`), sample: false }
  } catch (e) {
    const fallback = await loadSample()
    if (fallback.id === id) return { data: fallback, sample: true }
    throw e
  }
}

let sampleResults: Promise<RunResults> | null = null

function loadSampleResults(): Promise<RunResults> {
  sampleResults ??= import('./fixtures/run-results.sample.json').then((m) => m.default as unknown as RunResults)
  return sampleResults
}

/** The id of the committed sample results, for a link when a run has none yet. */
export async function sampleResultsId(): Promise<string> {
  return (await loadSampleResults()).run_id
}

export class SchemaError extends Error {}

/** A payload of another schema or version fails loudly instead of rendering half right. */
function checkSchema(data: RunResults): RunResults {
  const { schema, schema_version } = data as { schema?: unknown; schema_version?: unknown }
  if (schema !== RESULTS_SCHEMA || schema_version !== RESULTS_SCHEMA_VERSION) {
    throw new SchemaError(
      `expected ${RESULTS_SCHEMA} v${RESULTS_SCHEMA_VERSION}, got ${String(schema)} v${String(schema_version)}`,
    )
  }
  return data
}

// Results come from GET /api/runs/<id>/results (DbResultStore.load). The sample is used with
// ?fixture, or when the API is unreachable and the id is the sample's.
export async function getResults(id: string): Promise<Loaded<RunResults>> {
  if (fixtureForced()) {
    const sample = await loadSampleResults()
    if (sample.run_id !== id) throw new NotFoundError(id)
    return { data: sample, sample: true }
  }
  try {
    const data = await getJson<RunResults>(`/api/runs/${encodeURIComponent(id)}/results`)
    return { data: checkSchema(data), sample: false }
  } catch (e) {
    if (e instanceof SchemaError) throw e
    const fallback = await loadSampleResults()
    if (fallback.run_id === id) return { data: fallback, sample: true }
    throw e
  }
}

let sampleFindings: Promise<{ run_id: string; findings: Finding[] }> | null = null

function loadSampleFindings(): Promise<{ run_id: string; findings: Finding[] }> {
  sampleFindings ??= import('./fixtures/findings.sample.json').then(
    (m) => m.default as unknown as { run_id: string; findings: Finding[] },
  )
  return sampleFindings
}

// Findings come from GET /api/runs/<id>/findings; the sample (for the sample results' run) with
// ?fixture, or when the API is unreachable.
export async function getFindings(id: string): Promise<Loaded<Finding[]>> {
  if (fixtureForced()) {
    const sample = await loadSampleFindings()
    if (sample.run_id !== id) throw new NotFoundError(id)
    return { data: sample.findings, sample: true }
  }
  try {
    return { data: await getJson<Finding[]>(`/api/runs/${encodeURIComponent(id)}/findings`), sample: false }
  } catch (e) {
    const fallback = await loadSampleFindings()
    if (fallback.run_id === id) return { data: fallback.findings, sample: true }
    throw e
  }
}

/** A hosted run's status and steps (GET /api/runs/<id>); NotFoundError for an unknown run. */
export async function getProgress(id: string): Promise<RunProgress> {
  return getJson<RunProgress>(`/api/runs/${encodeURIComponent(id)}`)
}

/** What the run cost (GET /api/runs/<id>/cost), computed on read; NotFoundError for an unknown run. */
export async function getCost(id: string): Promise<RunCost> {
  return getJson<RunCost>(`/api/runs/${encodeURIComponent(id)}/cost`)
}

/** A project's docs index, PR scores, CUSUM and model states (GET /api/projects/<slug>/score-history);
 *  NotFoundError for an unknown project. */
export async function getScoreHistory(project: string): Promise<ScoreHistory> {
  return getJson<ScoreHistory>(`/api/projects/${encodeURIComponent(project)}/score-history`)
}
