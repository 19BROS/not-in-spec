import { useEffect, useState } from 'react'
import { getCost } from '../api'
import { num, usd } from '../format'
import type { RunCost } from '../types'
import { Card } from '../ui'

// What a run cost (SCRUM-117), from GET /api/runs/<id>/cost: the LLM calls this run sent, by role,
// and the answers it reused from earlier runs. A call without a price is not free (Groq's free
// tier, the FIIT proxy say nothing), so it is never added to the sum as $0, only named next to it.

const ROLE_LABEL: Record<string, string> = {
  'model-under-test': 'Models under test',
  'claim-extractor': 'Claim extractors',
  'task-writer': 'Task-text writer',
  'round-trip-solver': 'Round-trip solvers',
  judge: 'Judge',
  decision: 'jev (claim checks)',
}

function priced(cost: number, unpriced: number): string {
  return unpriced > 0 ? `${usd(cost)} + ${num(unpriced)} without a price` : usd(cost)
}

/** The total in one line, as the PR comment's header: `$0.031 (120 answers reused)`. */
function costHeadline(cost: RunCost): string {
  let text = usd(cost.cost_usd)
  if (cost.unpriced > 0) text += ` + ${num(cost.unpriced)} call${cost.unpriced === 1 ? '' : 's'} without a price`
  if (cost.reused > 0) text += ` (${num(cost.reused)} answer${cost.reused === 1 ? '' : 's'} reused)`
  return text
}

/** The run's cost by role. Shows nothing while it loads, or when the API has no cost for the run
 *  (an older API, or no database): the rest of the page does not depend on it. */
export function CostCard(props: { runId: string }) {
  const [loaded, setLoaded] = useState<{ runId: string; cost: RunCost } | null>(null)

  useEffect(() => {
    let live = true
    getCost(props.runId).then(
      (cost) => {
        if (live) setLoaded({ runId: props.runId, cost })
      },
      () => {
        // no cost for this run: the card stays hidden
      },
    )
    return () => {
      live = false
    }
  }, [props.runId])

  const cost = loaded?.runId === props.runId ? loaded.cost : null
  if (!cost) return null
  const anyUnpriced = cost.unpriced > 0 || cost.reused_unpriced > 0
  const empty = cost.roles.length === 0 && cost.reused === 0

  return (
    <Card
      title="Cost of this run"
      sub={
        <>
          {costHeadline(cost)}
          {anyUnpriced && ". A call without a price is not free: the provider did not say what it cost (Groq's free tier, the FIIT proxy)."}
        </>
      }
      flush={!empty}
    >
      {empty ? (
        <p className="muted small">This run sent no LLM calls.</p>
      ) : (
        <table className="table">
          <thead>
            <tr>
              <th>Role</th>
              <th className="num">Calls</th>
              <th className="num">Cost</th>
            </tr>
          </thead>
          <tbody>
            {cost.roles.map((r) => (
              <tr key={r.role}>
                <td title={r.role}>{ROLE_LABEL[r.role] ?? r.role}</td>
                <td className="num">{num(r.calls)}</td>
                <td className="num">{priced(r.cost_usd, r.unpriced)}</td>
              </tr>
            ))}
            {cost.reused > 0 && (
              <tr>
                <td className="muted" title="Answers taken from earlier runs: this run sent nothing for them">
                  Reused answers (saved)
                </td>
                <td className="num muted">{num(cost.reused)}</td>
                <td className="num muted">{priced(cost.saved_usd, cost.reused_unpriced)}</td>
              </tr>
            )}
          </tbody>
        </table>
      )}
    </Card>
  )
}
