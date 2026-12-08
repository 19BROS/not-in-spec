import { useEffect, useState } from 'react'
import { getProgress } from '../api'
import { signed } from '../format'
import type { ModelScore, RunScore } from '../types'
import { Card } from '../ui'

// The docs score of a PR run (design screen 3, docs/SCORING_PLAN.md §6.3), from the `score` of
// GET /api/runs/<id>. Every number and sentence is what the run stored and the API wrote
// (notinspec.report.score_texts, the same as the PR comment): the web computes no score, compares
// no percentages and writes no verdict. Main runs have no score; their trend is the docs index.

const MODE_LABEL: Record<ModelScore['mode'], string> = { base: 'uncalibrated', calibrated: 'calibrated' }

/** The levels the models have a change for, highest first (L3, L2, L1, L0), as the PR comment. */
function levelsOf(models: ModelScore[]): string[] {
  return [...new Set(models.flatMap((m) => Object.keys(m.per_level)))].sort().reverse()
}

/** The docs score panel for a stored score (or the one sentence why there is none). */
export function DocsScore(props: { score: RunScore }) {
  const s = props.score
  const scored = s.state === 'scored' && s.score != null
  const levels = levelsOf(s.models)

  return (
    <Card title="Docs score" sub="This PR against its baseline, the main run of its base commit">
      {scored ? (
        <div className="score-head">
          <div className={`score-value${s.fails ? ' tone-text-bad' : ''}`}>
            {s.score}
            <span className="score-of"> / 100</span>
          </div>
          <div>
            <p className="strong score-line">{s.headline}</p>
            {s.gate && <p className="small muted score-line">{s.gate}</p>}
          </div>
        </div>
      ) : (
        <p className={s.state === 'failed' ? 'tone-text-bad' : 'muted'}>{s.headline}.</p>
      )}

      {s.models.length > 0 && (
        <div className="table-scroll score-models">
          <table className="table">
            <caption>
              Each model's z (how unusual this PR's change is for it; below 0 is worse) and its change in
              success per level on the items this PR touched. The score combines the models' z, never their
              success rates. Group A: stable items whose request this PR changed; group B: new and replacing
              items. Uncalibrated: a typical PR is taken to change nothing.
            </caption>
            <thead>
              <tr>
                <th scope="col">Model</th>
                <th scope="col" className="num">
                  z
                </th>
                {levels.map((lv) => (
                  <th key={lv} scope="col" className="num">
                    {lv}
                  </th>
                ))}
                <th scope="col" className="num">
                  Group A items
                </th>
                <th scope="col" className="num">
                  Group B items
                </th>
                <th scope="col">Mode</th>
              </tr>
            </thead>
            <tbody>
              {s.models.map((m) => (
                <tr key={m.model}>
                  <th scope="row" className="mono">
                    {m.model}
                    {s.capped_by === m.model && <span className="pill tone-bad score-pill">capped the score</span>}
                  </th>
                  {m.z == null ? (
                    <td colSpan={levels.length + 3} className="muted">
                      No touched item: this model has no z.
                    </td>
                  ) : (
                    <>
                      <td className="num">{signed(m.z, 1)}</td>
                      {levels.map((lv) => (
                        <td key={lv} className="num">
                          {lv in m.per_level ? signed(m.per_level[lv], 2) : '–'}
                        </td>
                      ))}
                      <td className="num">{m.count_a}</td>
                      <td className="num">{m.count_b}</td>
                    </>
                  )}
                  <td>{MODE_LABEL[m.mode]}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {s.notes.length > 0 && (
        <ul className={`plain-list score-notes${s.removed_warning ? ' banner warn' : ' small muted'}`}>
          {s.notes.map((n) => (
            <li key={n}>{n}</li>
          ))}
        </ul>
      )}
    </Card>
  )
}

/** The run's docs score, fetched from GET /api/runs/<id>. Shows nothing while it loads, for a main
 *  run (no score), or when the API has none for the run (a CLI run, an older API, uploads off). */
export function ScoreCard(props: { runId: string }) {
  const [loaded, setLoaded] = useState<{ runId: string; score: RunScore } | null>(null)

  useEffect(() => {
    let live = true
    getProgress(props.runId).then(
      (run) => {
        if (live && run.score) setLoaded({ runId: props.runId, score: run.score })
      },
      () => {
        // no hosted run with this id: no panel
      },
    )
    return () => {
      live = false
    }
  }, [props.runId])

  const score = loaded?.runId === props.runId ? loaded.score : null
  return score ? (
    <div className="stack-gap">
      <DocsScore score={score} />
    </div>
  ) : null
}
