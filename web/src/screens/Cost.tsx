import { useEffect, useState } from 'react'
import { getCost } from '../api'
import { num } from '../format'
import type { RunCost } from '../types'
import { Card } from '../ui'

// What a run cost (SCRUM-117), from GET /api/runs/<id>/cost: the LLM calls this run logged, by
// role, and the answers it reused from earlier runs. The money texts come from the API
// (notinspec.cost), so the web never formats money itself. A call without a price is not free,
// so it is never added to the sum as $0, only named next to it ("unknown" when nothing has one).

const ROLE_LABEL: Record<string, string> = {
  'model-under-test': 'Models under test',
  'claim-extractor': 'Claim extractors',
  'task-writer': 'Task-text writer',
  'round-trip-solver': 'Round-trip solvers',
  judge: 'Judge',
  decision: 'jev (claim checks)',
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
          {cost.headline}.
          {anyUnpriced && ' A call without a price is not free: the provider did not report a price.'}
          {cost.reused > 0 && ' Reused answers come from earlier runs: this run sent nothing for them.'}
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
              <th scope="col">Role</th>
              <th scope="col" className="num">
                Calls logged
              </th>
              <th scope="col" className="num">
                Cost
              </th>
            </tr>
          </thead>
          <tbody>
            {cost.roles.map((r) => (
              <tr key={r.role}>
                <th scope="row">{ROLE_LABEL[r.role] ?? r.role}</th>
                <td className="num">{num(r.calls)}</td>
                <td className="num">{r.cost_text}</td>
              </tr>
            ))}
            {cost.reused > 0 && (
              <tr>
                <th scope="row" className="muted">
                  Reused answers (saved)
                </th>
                <td className="num muted">{num(cost.reused)}</td>
                <td className="num muted">{cost.saved_text}</td>
              </tr>
            )}
          </tbody>
        </table>
      )}
    </Card>
  )
}
