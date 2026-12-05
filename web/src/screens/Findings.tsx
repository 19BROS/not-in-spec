import { useState } from 'react'
import { runHref, type Tone } from '../format'
import type { Finding, FindingConfidence, FindingEvidence, ItemInfo, RunResults } from '../types'
import { Card, Pill } from '../ui'

// Findings of one run (design screen 5 "Findings", docs/design/README.md): problems in the docs
// that the cross-checks found (SPEC §6.5). Most trusted first, as the API sends them. Findings of
// NLI checks (`low`) wait for our team's review before the author sees them, so they are listed
// apart. The results, when the run has them, give each section its breadcrumb and page and the
// test items it affects.

const CONFIDENCE_TONE: Record<FindingConfidence, Tone> = { high: 'bad', medium: 'warn', low: 'muted' }

const CONFIDENCE_NOTE: Record<FindingConfidence, string> = {
  high: 'Deterministic check: the docs and the code disagree.',
  medium: 'Read from hand-written type text by heuristics: very likely, worth a look.',
  low: 'An NLI check: our team reviews it before the author sees it (SPEC §6.5).',
}

const EVIDENCE_LABEL: Record<string, string> = {
  claim: 'Claim from the docs',
  signature: 'Signature in the code',
  parameter: 'Parameter in the docs',
  constraint: 'Constraint in the docs',
  change: 'Change in the changelog',
  call_record: 'Call in an example',
  example: 'Example in the docs',
}

interface Section {
  breadcrumb: string
  source: string
}

function sectionsOf(results: RunResults | null): Map<string, Section> {
  const out = new Map<string, Section>()
  for (const i of results?.items ?? []) out.set(i.chunk_id, { breadcrumb: i.breadcrumb, source: i.source })
  return out
}

function chunksOf(f: Finding): string[] {
  return [...new Set(f.evidence.map((e) => e.chunk_id).filter((c): c is string => c !== null))]
}

function where(f: Finding, sections: Map<string, Section>): string {
  const chunk = chunksOf(f)[0]
  const known = chunk ? sections.get(chunk) : undefined
  if (known) return known.source
  const e = f.evidence[0]
  return e.section_id?.split('#')[0] ?? e.pointer ?? '–'
}

export function Findings(props: { runId: string; findings: Finding[]; results: RunResults | null; selected?: string | null }) {
  const { findings } = props
  const sections = sectionsOf(props.results)
  const [selected, setSelected] = useState<string | null>(props.selected ?? findings[0]?.key ?? null)
  const reported = findings.filter((f) => f.confidence !== 'low')
  const review = findings.filter((f) => f.confidence === 'low')
  const finding = findings.find((f) => f.key === selected)
  const checks = [...new Set(findings.map((f) => f.check))].sort()

  return (
    <>
      <div className="page-head">
        <h1>Findings</h1>
        <p className="muted">
          {findings.length === 0
            ? 'No problems in the documentation found by the cross-checks in this run.'
            : `${findings.length} ${findings.length === 1 ? 'problem' : 'problems'} in the documentation, found by the automatic cross-checks ${checks.join(', ')}. Select one to see the details.`}
        </p>
      </div>

      {findings.length === 0 ? (
        <Card title="No findings">
          <p className="muted">
            Either the cross-checks found nothing, or they did not run for this run. The{' '}
            <a href={runHref(props.runId, 'results')}>results</a> are on their own page.
          </p>
        </Card>
      ) : (
        <div className="split">
          <div>
            <FindingList
              title="Open findings"
              sub="Each finding links to the section where it appears"
              findings={reported}
              empty="None that need no review."
              sections={sections}
              selected={selected}
              onSelect={setSelected}
            />
            {review.length > 0 && (
              <div className="stack-top">
                <FindingList
                  title="Waiting for our review"
                  sub="NLI checks: not shown to the docs author or used to fail CI until our team reviewed them"
                  findings={review}
                  sections={sections}
                  selected={selected}
                  onSelect={setSelected}
                />
              </div>
            )}
          </div>
          {finding && <FindingDetail runId={props.runId} finding={finding} sections={sections} results={props.results} />}
        </div>
      )}
    </>
  )
}

function FindingList(props: {
  title: string
  sub: string
  findings: Finding[]
  empty?: string
  sections: Map<string, Section>
  selected: string | null
  onSelect: (key: string) => void
}) {
  return (
    <Card title={props.title} sub={props.sub} flush>
      {props.findings.length === 0 ? (
        <p className="muted pad">{props.empty}</p>
      ) : (
        <table className="table">
          <thead>
            <tr>
              <th>Check</th>
              <th>Where</th>
              <th>What is wrong</th>
            </tr>
          </thead>
          <tbody>
            {props.findings.map((f) => (
              <tr
                key={f.key}
                className={`clickable${props.selected === f.key ? ' selected' : ''}`}
                tabIndex={0}
                onClick={() => props.onSelect(f.key)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault()
                    props.onSelect(f.key)
                  }
                }}
              >
                <td>
                  <Pill tone={CONFIDENCE_TONE[f.confidence]}>{f.check}</Pill>
                </td>
                <td className="mono small nowrap">{where(f, props.sections)}</td>
                <td>{f.message}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Card>
  )
}

function affected(results: RunResults | null, chunks: string[]): { items: ItemInfo[]; failed: number } {
  if (!results) return { items: [], failed: 0 }
  const items = results.items.filter((i) => chunks.includes(i.chunk_id))
  const ids = new Set(items.map((i) => i.id))
  const failed = new Set(
    results.results
      .filter((r) => ids.has(r.item_id) && r.status === 'evaluated' && r.category !== 'success' && r.category !== 'unclear')
      .map((r) => r.item_id),
  ).size
  return { items, failed }
}

function FindingDetail(props: { runId: string; finding: Finding; sections: Map<string, Section>; results: RunResults | null }) {
  const f = props.finding
  const chunks = chunksOf(f)
  const impact = affected(props.results, chunks)
  const byRef = new Map(f.evidence.map((e) => [e.ref, e]))
  return (
    <section className="card detail">
      <div className="card-head">
        <div>
          <h2 className="card-title">
            {f.check} · {f.kind.replace(/-/g, ' ')}
          </h2>
          <p className="card-sub mono">{f.subject}</p>
        </div>
      </div>
      <div className="card-body">
        <p className="claim-big">{f.message}</p>
        <p className="small">
          <Pill tone={CONFIDENCE_TONE[f.confidence]}>{f.confidence} confidence</Pill>{' '}
          <span className="muted">{CONFIDENCE_NOTE[f.confidence]}</span>
        </p>

        {f.evidence.map((e) => (
          <EvidenceBlock key={e.ref} runId={props.runId} evidence={e} sections={props.sections} />
        ))}

        {f.nli.length > 0 && (
          <>
            <h3 className="label">NLI scores</h3>
            <ul className="plain-list small">
              {f.nli.map((n) => (
                <li key={`${n.premise}|${n.hypothesis}`}>
                  “{byRef.get(n.premise)?.text ?? n.premise}” ⇒ “{byRef.get(n.hypothesis)?.text ?? n.hypothesis}”: contradiction{' '}
                  {n.scores.contradiction.toFixed(2)}, neutral {n.scores.neutral.toFixed(2)}, entailment{' '}
                  {n.scores.entailment.toFixed(2)}
                </li>
              ))}
            </ul>
          </>
        )}

        {props.results && chunks.length > 0 && (
          <>
            <h3 className="label">Impact</h3>
            <p className="small">
              {impact.items.length === 0 ? (
                <span className="muted">No test item of this run is about these sections.</span>
              ) : (
                <>
                  <Pill tone={impact.failed > 0 ? 'bad' : 'muted'}>
                    {impact.failed} of {impact.items.length} test items failed
                  </Pill>{' '}
                  <span className="muted">in {chunks.length === 1 ? 'this section' : 'these sections'}, by any model or mode</span>
                </>
              )}
            </p>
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

function EvidenceBlock(props: { runId: string; evidence: FindingEvidence; sections: Map<string, Section> }) {
  const e = props.evidence
  const section = e.chunk_id ? props.sections.get(e.chunk_id) : undefined
  const link = e.chunk_id ? `${runHref(props.runId, 'results')}?${new URLSearchParams({ section: e.chunk_id })}` : null
  return (
    <div className="evidence">
      <h3 className="label">{EVIDENCE_LABEL[e.kind] ?? e.kind}</h3>
      <p className="small muted">
        {section ? (
          <>
            {section.breadcrumb} · <span className="mono">{section.source}</span>
          </>
        ) : (
          <span className="mono">{e.section_id ?? e.pointer}</span>
        )}
        {link && (
          <>
            {' '}
            · <a href={link}>test items of this section</a>
          </>
        )}
      </p>
      {e.quote && e.quote !== e.text && <pre className="code">{e.quote}</pre>}
      <p className="small">{e.text}</p>
    </div>
  )
}
