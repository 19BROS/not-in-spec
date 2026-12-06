import { useState } from 'react'
import { runHref, type Tone } from '../format'
import type { Finding, FindingConfidence, FindingEvidence, RunResults } from '../types'
import { Card, Pill } from '../ui'

// Findings of one run (design screen 5 "Findings", docs/design/README.md): problems in the docs
// that the cross-checks found (SPEC §6.5), most trusted first, as the API sends them. `low`
// findings are not reported to the docs author until our team reviewed them, and this page is
// public, so they are never shown here, whatever the API sends.

const CONFIDENCE_TONE: Record<FindingConfidence, Tone> = { high: 'bad', medium: 'warn', low: 'muted' }

const EVIDENCE_LABEL: Record<string, string> = {
  claim: 'Claim',
  signature: 'Signature',
  parameter: 'Parameter entry',
  constraint: 'Constraint',
  change: 'Change',
  call_record: 'Call in an example',
  example: 'Example',
}

/** The docs pages a finding is about, the first one for the list. */
function pages(f: Finding): string[] {
  return [...new Set(f.evidence.map((e) => e.source ?? e.pointer).filter((s): s is string => s !== null))]
}

export function Findings(props: { runId: string; findings: Finding[]; results: RunResults | null; selected?: string | null }) {
  const findings = props.findings.filter((f) => f.confidence !== 'low')
  const [selected, setSelected] = useState<string | null>(props.selected ?? null)
  const finding = findings.find((f) => f.key === selected) ?? findings[0]
  const checks = [...new Set(findings.map((f) => f.check))].sort()

  // keep the selection in the URL, so a finding can be linked (as Claims does)
  const select = (key: string) => {
    setSelected(key)
    window.history.replaceState(null, '', `${runHref(props.runId, 'findings')}?${new URLSearchParams({ finding: key })}`)
  }

  return (
    <>
      <div className="page-head">
        <h1>Findings</h1>
        <p className="muted">
          {findings.length === 0
            ? 'Problems in the documentation, found by automatic cross-checks.'
            : `${findings.length} ${findings.length === 1 ? 'problem' : 'problems'} in the documentation, found by the automatic cross-checks (${checks.join(', ')}). Select one to see the details.`}
        </p>
      </div>

      {!finding ? (
        <Card title="No findings">
          <p className="muted">
            The cross-checks reported nothing for this run, or they did not run. The{' '}
            <a href={runHref(props.runId, 'results')}>results</a> are on their own page.
          </p>
        </Card>
      ) : (
        <div className="split">
          <Card title="Open findings" flush>
            <table className="table">
              <thead>
                <tr>
                  <th>Check</th>
                  <th>Where</th>
                  <th>What is wrong</th>
                </tr>
              </thead>
              <tbody>
                {findings.map((f) => (
                  <tr
                    key={f.key}
                    className={`clickable${finding.key === f.key ? ' selected' : ''}`}
                    tabIndex={0}
                    onClick={() => select(f.key)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault()
                        select(f.key)
                      }
                    }}
                  >
                    <td>
                      <Pill tone={CONFIDENCE_TONE[f.confidence]}>{f.check}</Pill>
                    </td>
                    <td className="mono small">{pages(f)[0] ?? '–'}</td>
                    <td>{f.message}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </Card>
          <FindingDetail runId={props.runId} finding={finding} results={props.results} />
        </div>
      )}
    </>
  )
}

function FindingDetail(props: { runId: string; finding: Finding; results: RunResults | null }) {
  const f = props.finding
  const texts = new Map(f.evidence.map((e) => [e.ref, e.text]))
  return (
    <section className="card detail">
      <div className="card-head">
        <div>
          <h2 className="card-title">
            {f.check} · {f.kind.replace(/-/g, ' ')}
          </h2>
          <p className="card-sub mono">{f.subject}</p>
        </div>
        <Pill tone={CONFIDENCE_TONE[f.confidence]}>{f.confidence} confidence</Pill>
      </div>
      <div className="card-body">
        <p className="claim-big">{f.message}</p>

        {f.evidence.map((e) => (
          <EvidenceBlock key={e.ref} runId={props.runId} evidence={e} results={props.results} />
        ))}

        {f.nli.length > 0 && (
          <>
            <h3 className="label">NLI scores</h3>
            <ul className="plain-list small">
              {f.nli.map((n) => (
                <li key={`${n.premise}|${n.hypothesis}`}>
                  “{texts.get(n.premise) ?? n.premise}” ⇒ “{texts.get(n.hypothesis) ?? n.hypothesis}”: contradiction{' '}
                  {n.scores.contradiction.toFixed(2)}, neutral {n.scores.neutral.toFixed(2)}, entailment{' '}
                  {n.scores.entailment.toFixed(2)}
                  {n.scores.truncated && ' (premise cut)'}
                </li>
              ))}
            </ul>
          </>
        )}

        {Object.keys(f.versions).length > 0 && (
          <p className="small muted">
            {Object.entries(f.versions)
              .map(([k, v]) => `${k} ${v}`)
              .join(' · ')}
          </p>
        )}
      </div>
    </section>
  )
}

/** One side of the comparison. `ref` tells apart two sides of one kind (K2: `….annotation` and
 * `….documented`), whichever check made them. */
function EvidenceBlock(props: { runId: string; evidence: FindingEvidence; results: RunResults | null }) {
  const e = props.evidence
  const items = e.chunk_id ? (props.results?.items.filter((i) => i.chunk_id === e.chunk_id).length ?? 0) : 0
  return (
    <div className="evidence">
      <h3 className="label">{EVIDENCE_LABEL[e.kind] ?? e.kind}</h3>
      <p className="small mono muted">{e.ref}</p>
      <pre className="code">{e.quote ?? e.text}</pre>
      {e.quote !== null && e.quote !== e.text && <p className="small">{e.text}</p>}
      <p className="small muted">
        {e.breadcrumb ?? e.pointer ?? 'section not in this run'}
        {e.source && (
          <>
            {' '}
            · <span className="mono">{e.source}</span>
          </>
        )}
        {e.chunk_id && items > 0 && (
          <>
            {' '}
            ·{' '}
            <a href={`${runHref(props.runId, 'results')}?${new URLSearchParams({ section: e.chunk_id })}`}>
              {items} test {items === 1 ? 'item' : 'items'} of this section
            </a>
          </>
        )}
      </p>
    </div>
  )
}
