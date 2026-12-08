import { useEffect, useState } from 'react'
import { NotFoundError, getFindings, getResults, getRun, listRuns, sampleResultsId, type Loaded } from './api'
import { historyHref, runHref } from './format'
import { Claims } from './screens/Claims'
import { Findings } from './screens/Findings'
import { History } from './screens/History'
import { Progress } from './screens/Progress'
import { Results } from './screens/Results'
import { RunDashboard } from './screens/RunDashboard'
import { Runs } from './screens/Runs'
import { Symbols } from './screens/Symbols'
import type { DemoRun, Finding, RunResults, RunSummary } from './types'
import { Layout, Message, type NavItem } from './ui'

// Tiny hash router (no dependency):
//   #/                     runs list
//   #/runs/<id>            run dashboard
//   #/runs/<id>/claims     claims (+ ?status=&extractor=&source=&q=&claim=)
//   #/runs/<id>/symbols    symbols
//   #/runs/<id>/results    results (per level, model and mode)
//   #/runs/<id>/progress   progress of a hosted run, polled while it goes
//   #/runs/<id>/findings   findings of the cross-checks (+ ?finding=<key>)
//   #/projects/<slug>/history   a project's docs index, PR scores, CUSUM and model states

type RunPage = 'run' | 'claims' | 'symbols' | 'results' | 'progress' | 'findings'
type Route =
  | { page: 'runs' }
  | { page: RunPage; id: string; query: URLSearchParams; qs: string }
  | { page: 'history'; project: string }
  | { page: 'notfound' }

function parseHash(hash: string): Route {
  const raw = hash.replace(/^#/, '') || '/'
  const at = raw.indexOf('?')
  const path = at < 0 ? raw : raw.slice(0, at)
  const qs = at < 0 ? '' : raw.slice(at + 1)
  const parts = path.split('/').filter(Boolean)
  if (parts.length === 0) return { page: 'runs' }
  if (parts[0] === 'projects' && parts.length === 3 && parts[2] === 'history') {
    try {
      return { page: 'history', project: decodeURIComponent(parts[1]) }
    } catch {
      return { page: 'notfound' }
    }
  }
  if (parts[0] === 'runs' && parts.length >= 2 && parts.length <= 3) {
    let id: string
    try {
      id = decodeURIComponent(parts[1])
    } catch {
      return { page: 'notfound' }
    }
    const sub = parts[2] ?? ''
    const page: RunPage | null =
      sub === ''
        ? 'run'
        : sub === 'claims' ||
            sub === 'symbols' ||
            sub === 'results' ||
            sub === 'progress' ||
            sub === 'findings'
          ? sub
          : null
    if (page) return { page, id, query: new URLSearchParams(qs), qs }
  }
  return { page: 'notfound' }
}

function useRoute(): Route {
  const [route, setRoute] = useState(() => parseHash(window.location.hash))
  useEffect(() => {
    const onChange = () => {
      setRoute(parseHash(window.location.hash))
      window.scrollTo(0, 0)
    }
    window.addEventListener('hashchange', onChange)
    return () => window.removeEventListener('hashchange', onChange)
  }, [])
  return route
}

type Async<T> = { key: string; data?: Loaded<T>; error?: unknown }

function errorText(e: unknown): string {
  return e instanceof Error ? e.message : String(e)
}

function App() {
  const route = useRoute()
  const runId =
    route.page === 'run' ||
    route.page === 'claims' ||
    route.page === 'symbols' ||
    route.page === 'results' ||
    route.page === 'progress' ||
    route.page === 'findings'
      ? route.id
      : null
  // results are their own document (GET /api/runs/<id>/results), not part of the demo run
  const onResults = route.page === 'results'
  // progress is its own document too (GET /api/runs/<id>), polled by the screen itself
  const onProgress = route.page === 'progress'
  // findings too (GET /api/runs/<id>/findings); the page counts the test items of their sections
  const onFindings = route.page === 'findings'
  const needsResults = onResults || onFindings
  const demoRunId = needsResults || onProgress ? null : runId
  const onRuns = route.page === 'runs'

  const [runs, setRuns] = useState<Async<RunSummary[]> | null>(null)
  const [run, setRun] = useState<Async<DemoRun> | null>(null)
  const [results, setResults] = useState<Async<RunResults> | null>(null)
  const [findings, setFindings] = useState<Async<Finding[]> | null>(null)
  const [sampleId, setSampleId] = useState<string | null>(null)

  // the list is reloaded every time it is opened, so a new CLI run shows up
  useEffect(() => {
    if (!onRuns) return
    let live = true
    listRuns().then(
      (data) => live && setRuns({ key: 'runs', data }),
      (error: unknown) => live && setRuns({ key: 'runs', error }),
    )
    return () => {
      live = false
    }
  }, [onRuns])

  useEffect(() => {
    if (!demoRunId) return
    let live = true
    getRun(demoRunId).then(
      (data) => live && setRun({ key: demoRunId, data }),
      (error: unknown) => live && setRun({ key: demoRunId, error }),
    )
    return () => {
      live = false
    }
  }, [demoRunId])

  useEffect(() => {
    if (!onFindings || !runId) return
    let live = true
    getFindings(runId).then(
      (data) => live && setFindings({ key: runId, data }),
      (error: unknown) => live && setFindings({ key: runId, error }),
    )
    return () => {
      live = false
    }
  }, [onFindings, runId])

  useEffect(() => {
    if (!needsResults || !runId) return
    let live = true
    getResults(runId).then(
      (data) => live && setResults({ key: runId, data }),
      (error: unknown) => {
        if (!live) return
        setResults({ key: runId, error })
        // only now: the 22 KB sample is for the link in the error message
        sampleResultsId().then(
          (id) => live && setSampleId(id),
          () => undefined,
        )
      },
    )
    return () => {
      live = false
    }
  }, [needsResults, runId])

  const current = demoRunId && run?.key === demoRunId ? run : null
  const currentResults = needsResults && runId && results?.key === runId ? results : null
  const currentFindings = onFindings && runId && findings?.key === runId ? findings : null
  const loaded = current?.data?.data ?? currentResults?.data?.data ?? null

  useEffect(() => {
    document.title = loaded ? `${loaded.project} · NOT-IN-SPEC` : 'NOT-IN-SPEC'
  }, [loaded])

  const nav: NavItem[] = [{ label: 'Runs', href: '#/', active: onRuns }]
  if (route.page === 'history') {
    nav.push(
      { label: route.project, href: '', active: false },
      { label: 'History', href: historyHref(route.project), active: true },
    )
  }
  if (runId) {
    nav.push(
      { label: loaded?.project ?? 'Run', href: '', active: false },
      { label: 'Progress', href: runHref(runId, 'progress'), active: onProgress },
      { label: 'Dashboard', href: runHref(runId), active: route.page === 'run' },
      { label: 'Results', href: runHref(runId, 'results'), active: onResults },
      { label: 'Findings', href: runHref(runId, 'findings'), active: onFindings },
      { label: 'Claims', href: runHref(runId, 'claims'), active: route.page === 'claims' },
      { label: 'Symbols', href: runHref(runId, 'symbols'), active: route.page === 'symbols' },
    )
    // the sample data is not in the database, so its project has no history
    if (loaded && !(current?.data?.sample ?? currentResults?.data?.sample))
      nav.push({ label: 'History', href: historyHref(loaded.project), active: false })
  }

  const pageName =
    route.page === 'claims'
      ? 'Claims'
      : route.page === 'symbols'
        ? 'Symbols'
        : onResults
          ? 'Results'
          : onProgress
            ? 'Progress'
            : onFindings
              ? 'Findings'
              : null
  const crumbs = (
    <>
      <a href="#/">Runs</a>
      {runId && (
        <>
          <span className="sep">/</span>
          {pageName ? <a href={runHref(runId)}>{loaded?.project ?? runId}</a> : <span>{loaded?.project ?? runId}</span>}
        </>
      )}
      {route.page === 'history' && (
        <>
          <span className="sep">/</span>
          <span>{route.project}</span>
          <span className="sep">/</span>
          <span>History</span>
        </>
      )}
      {pageName && (
        <>
          <span className="sep">/</span>
          <span>{pageName}</span>
        </>
      )}
    </>
  )

  let body
  let sample = false
  if (route.page === 'notfound') {
    body = (
      <Message title="Page not found">
        <a href="#/">Back to runs</a>
      </Message>
    )
  } else if (route.page === 'history') {
    body = <History key={route.project} project={route.project} />
  } else if (route.page === 'runs') {
    if (!runs) body = <p className="muted">Loading runs…</p>
    else if (runs.error || !runs.data) body = <Message title="Could not load runs">{errorText(runs.error)}</Message>
    else {
      sample = runs.data.sample
      body = <Runs runs={runs.data.data} />
    }
  } else if (onFindings) {
    // the results are optional here: a run without them still shows its findings
    if (!currentFindings || !currentResults) body = <p className="muted">Loading findings…</p>
    else if (currentFindings.error || !currentFindings.data)
      body = (
        <Message title={currentFindings.error instanceof NotFoundError ? 'Run not found' : 'Could not load the findings'}>
          <p className="muted">
            {currentFindings.error instanceof NotFoundError ? (
              <>
                No run <code>{runId}</code>. <a href="#/">Back to runs</a>
              </>
            ) : (
              <>{errorText(currentFindings.error)}. Is the API running?</>
            )}
          </p>
        </Message>
      )
    else {
      sample = currentFindings.data.sample
      body = (
        <Findings
          key={runId}
          runId={runId ?? ''}
          findings={currentFindings.data.data}
          results={currentResults.data?.data ?? null}
          selected={route.query.get('finding')}
        />
      )
    }
  } else if (onProgress && runId) {
    body = <Progress key={runId} runId={runId} />
  } else if (onResults) {
    if (!currentResults) body = <p className="muted">Loading results…</p>
    else if (currentResults.error || !currentResults.data)
      body = (
        <Message title={currentResults.error instanceof NotFoundError ? 'No results yet' : 'Could not load the results'}>
          <p className="muted">
            {currentResults.error instanceof NotFoundError
              ? <>Run <code>{runId}</code> has no results in the database yet.</>
              : <>{errorText(currentResults.error)}. Is the API running?</>}{' '}
            {sampleId && (
              <>
                Sample results: <a href={`?fixture#${runHref(sampleId, 'results').slice(1)}`}>open</a>.
              </>
            )}
          </p>
        </Message>
      )
    else {
      sample = currentResults.data.sample
      body = (
        <Results
          key={runId}
          results={currentResults.data.data}
          sample={currentResults.data.sample}
          item={route.query.get('item')}
          section={route.query.get('section')}
          model={route.query.get('model')}
          mode={route.query.get('mode')}
        />
      )
    }
  } else if (!current) {
    body = <p className="muted">Loading run…</p>
  } else if (current.error || !current.data) {
    body =
      current.error instanceof NotFoundError ? (
        <Message title="Run not found">
          <p className="muted">
            No dashboard for <code>{runId}</code> yet. A hosted run that is still going has its{' '}
            <a href={runHref(runId!, 'progress')}>progress</a> instead. <a href="#/">Back to runs</a>
          </p>
        </Message>
      ) : (
        <Message title="Could not load the run">
          <p className="muted">
            {errorText(current.error)}. Is the API running (<code>uv run uvicorn notinspec_api.main:app</code> from the
            repo root)? The sample run is at <a href="?fixture#/">?fixture</a>.
          </p>
        </Message>
      )
  } else {
    sample = current.data.sample
    const data = current.data.data
    if (route.page === 'run') body = <RunDashboard run={data} />
    else if (route.page === 'claims') body = <Claims key={route.qs} run={data} query={route.query} />
    else body = <Symbols run={data} />
  }

  return (
    <Layout nav={nav} crumbs={crumbs} sample={sample}>
      {body}
    </Layout>
  )
}

export default App
