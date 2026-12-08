// Contract: run.json v0 (docs/plans/demo-cli-web.md). Field names are binding for core and web.

export type StepId = 'read' | 'inventory' | 'claims' | 'grounding' | 'tests' | 'models' | 'evaluate'
// running: evaluation paused (quota) and the worker will retry; the detail says until when
export type StepStatus = 'done' | 'running' | 'skipped' | 'failed' | 'not_implemented'

export interface Step {
  id: StepId
  label: string
  status: StepStatus
  detail?: string
}

export interface RunCounts {
  files: number
  chunks: number
  symbols: number
  parameters: number
  changes: number
  warnings: number
  claims: number | null
  claims_kept: number | null
}

export interface DocumentRow {
  source: string
  chunks: number
  tokens: number
  symbols: number
  claims: number
  claims_kept: number
}

export interface SymbolRow {
  path: string
  kind: string
  source: string | null
  parameters: string[]
}

export interface Change {
  symbol: string
  kind: string
  version: string | null
  parameter: string | null
  replacement: string | null
}

export const CLAIM_STATUSES = [
  'kept',
  'citation_not_found',
  'not_checkable',
  'nli_neutral',
  'nli_contradiction',
  'id_missing',
] as const
export type ClaimStatus = (typeof CLAIM_STATUSES)[number]

export interface NliScores {
  entailment: number
  neutral: number
  contradiction: number
  truncated: boolean
}

export interface Claim {
  id: string
  extractor: string
  source: string
  breadcrumb: string
  chunk_id: string
  type: string
  text: string
  citation: string
  status: ClaimStatus
  premise: string | null
  nli: NliScores | null
  missing: string[]
}

export interface ClaimsBlock {
  sources: string[]
  extractors: string[]
  counts: Record<string, Partial<Record<ClaimStatus, number>>>
  versions: Record<string, unknown>
  items: Claim[]
}

export interface DemoRun {
  schema: 'notinspec-demo-run'
  schema_version: 0
  id: string
  project: string
  created_at: string
  commit: string
  tool_version: string
  docs: { sphinx_version: string | null; input_hash: string; config_hash: string }
  counts: RunCounts
  steps: Step[]
  documents: DocumentRow[]
  symbols: SymbolRow[]
  changes: Change[]
  warnings: string[]
  claims: ClaimsBlock | null
}

/** One row of GET /api/demo/runs. */
export type RunStatus = 'queued' | 'running' | 'done' | 'error'

export interface RunSummary {
  id: string
  project: string
  created_at: string
  commit: string
  /** null while the run has no run.json yet (queued, running, failed input) */
  counts: RunCounts | null
  // only runs from the database (GET /api/runs, notinspec.db.reads.RunSummary) have these
  trigger?: string
  status?: RunStatus
  /** the regression gate's verdict; null while not gated */
  verdict?: 'pass' | 'fail' | null
  error?: string | null
  /** the run has a run.json: link to the dashboard (queued runs and failed inputs have none) */
  document?: boolean
  /** the run has results: link to the results screen */
  results?: boolean
}

/** What a run cost (GET /api/runs/<id>/cost, notinspec.cost.RunCost): money in USD. A call
 *  without a price from the provider is not free, so it is counted apart. `headline` and the
 *  `*_text` fields are core's texts: the web shows them as they are. */
export interface RoleCost {
  role: string
  /** calls logged: a request answered from the cache is logged at $0 */
  calls: number
  cost_usd: number
  unpriced: number
  /** "$0.031", "$0.031 + 4 without a price" or "unknown (4 without a price)" */
  cost_text: string
}

export interface RunCost {
  /** "$0.031 (120 answers reused)", as the PR comment's header */
  headline: string
  cost_usd: number
  calls: number
  unpriced: number
  /** answers taken from earlier runs: this run sent nothing for them */
  reused: number
  /** what the reused answers cost when they were first asked */
  saved_usd: number
  reused_unpriced: number
  saved_text: string
  roles: RoleCost[]
}

// Run results (notinspec.results, schema "notinspec-run-results" v1): what GET /api/runs/<id>/results
// returns. Every number belongs to one level, model and mode; nothing is averaged across them.

export type Level = 'L0' | 'L1' | 'L2' | 'L3' | 'L4'
export const LEVELS: Level[] = ['L0', 'L1', 'L2', 'L3', 'L4']
export type Mode = 'none' | 'retrieved' | 'gold'
export type Availability = 'available' | 'not-implemented' | 'no-items' | 'skipped' | 'failed' | 'out-of-scope'
export type ModelState = 'done' | 'stopped' | 'unavailable'
export type ResultStatus = 'evaluated' | 'not-evaluated' | 'no-answer'
/** notinspec.results.Category: L0–L2 use the first five, L3 (and L4) the SPEC §6.10 table */
export type Category =
  | 'success'
  | 'wrong-answer'
  | 'unclear' // L2: NLI neutral, evaluated but not passed (#100)
  | 'invalid-format'
  | 'invented'
  | 'wrong-symbol'
  | 'wrong-arguments'
  | 'hallucinated-api'
  | 'deprecated-api'
  | 'api-bypass'
export const RESULTS_SCHEMA = 'notinspec-run-results'
export const RESULTS_SCHEMA_VERSION = 1

export interface ModelRun {
  model: string
  provider: string
  params: Record<string, unknown>
  state: ModelState
  reason: string | null
}

export interface LevelState {
  level: Level
  availability: Availability
  reason: string | null
}

export interface ItemInfo {
  id: string
  level: Level
  kind: string
  symbol: string | null
  parameter: string | null
  chunk_id: string
  breadcrumb: string
  source: string
  task: string
  paraphrases: string[]
  reference: string
  options: { id: string; text: string }[]
}

export interface Result {
  item_id: string
  level: Level
  model: string
  mode: Mode
  status: ResultStatus
  paraphrase: number
  repeat: number
  option_order: string[] | null
  answer: string | null
  call: string | null
  score: number | null
  category: Category | null
  deprecated_kind: 'deprecated' | 'removed' | null
  detail: Record<string, unknown>
  evaluator: string | null
  evaluator_version: number | null
  reason: string | null
  tokens_in: number | null
  tokens_out: number | null
  cost_usd: number | null
}

export interface Tally {
  results: number
  items: number
  evaluated: number
  passed: number
  not_evaluated: number
  no_answer: number
  success_rate: number | null
  mean_score: number | null
  categories: Partial<Record<Category, number>>
}

export interface Cell {
  level: Level
  model: string
  mode: Mode
  tally: Tally
}

export interface SectionCell extends Cell {
  chunk_id: string
  breadcrumb: string
  source: string
}

export interface RunResults {
  schema: typeof RESULTS_SCHEMA
  schema_version: typeof RESULTS_SCHEMA_VERSION
  run_id: string
  project: string
  created_at: string
  tool_version: string
  modes: Mode[]
  models: ModelRun[]
  levels: LevelState[]
  items: ItemInfo[]
  results: Result[]
  cells: Cell[]
  sections: SectionCell[]
}

// Run status (GET /api/runs/<id>, SPEC §11.1): what the hosted worker records while a run goes,
// for the run progress screen (notinspec.db.progress, #121).
export type ProgressStatus = 'pending' | 'running' | 'done' | 'failed' | 'skipped'

export interface ProgressStep {
  id: 'read' | 'claims' | 'tests' | 'models' | 'score'
  label: string
  status: ProgressStatus
  detail: string | null
  /** the `models` step only: answers so far of items × models × modes */
  done: number | null
  total: number | null
  started_at: string | null
  finished_at: string | null
  /** a running step of a paused run: when the worker goes on */
  retry_at: string | null
}

export interface RunProgress {
  run_id: string
  status: RunStatus
  verdict: 'pass' | 'fail' | null
  error: string | null
  error_kind: string | null
  started_at: string | null
  finished_at: string | null
  /** [] until a worker picks the run up */
  steps: ProgressStep[]
  /** the PR's docs score; null for main runs, absent from an API older than the score */
  score?: RunScore | null
}

/** Why a PR run has its docs score or none (notinspec.db.reads.run_score). */
export type ScoreState = 'scored' | 'no-touched-item' | 'no-baseline' | 'pending' | 'failed' | 'skipped'

/** One model's part of a PR's docs score (score_point). */
export interface ModelScore {
  model: string
  /** base: uncalibrated (SCORING_PLAN §5.1); calibrated: against its own history (§5.2) */
  mode: 'base' | 'calibrated'
  provider: string | null
  e: number | null
  se: number | null
  /** null: the PR touched none of this model's items */
  z: number | null
  /** the effect per level, e.g. { L3: -0.45, L2: -0.1 } */
  per_level: Record<string, number>
  /** stable items whose request the PR changed (group A) */
  count_a: number
  /** new and replacing items (group B) */
  count_b: number
}

/** The `score` of GET /api/runs/<id> (SPEC §11.1): the stored docs score with its breakdown and the
 *  PR comment's sentences (notinspec.report.score_texts), so the web formats no score text itself. */
export interface RunScore {
  state: ScoreState
  score: number | null
  z: number | null
  threshold: number | null
  /** the model whose z fell below the single-model guard, so the score is capped */
  capped_by: string | null
  /** at least 2 models have a z */
  hard: boolean | null
  fails: boolean | null
  /** fails, but every score only warns for now */
  warning: boolean
  removed: number | null
  baseline_items: number | null
  removed_warning: boolean
  scoring_version: number | null
  models: ModelScore[]
  /** the first line: the score and its percentile, or why there is none */
  headline: string
  /** removed items, fewer than 2 models */
  notes: string[]
  /** what a score below the threshold means now; null without a score */
  gate: string | null
}

/** One side of a finding's comparison (notinspec.findings.Evidence). */
export interface FindingEvidence {
  kind: string // claim, signature, parameter, constraint, change, call_record, example
  ref: string
  text: string
  section_id: string | null
  pointer: string | null
  chunk_id: string | null
  quote: string | null // the docs text the author can search for
  span: [number, number] | null
  /** the section's place in the docs, added by the API (section_id is a hash) */
  breadcrumb: string | null
  source: string | null
}

export interface FindingNli {
  premise: string // an evidence ref
  hypothesis: string
  scores: {
    entailment: number
    neutral: number
    contradiction: number
    truncated: boolean // the premise did not fit the model's limit and its end was cut
    answered_model: string | null
  }
}

export type FindingConfidence = 'high' | 'medium' | 'low'

/** GET /api/runs/<id>/findings (notinspec.db.reads.FindingView), most trusted first. */
export interface Finding {
  key: string
  check: string // K1 … K7
  kind: string
  subject: string
  message: string
  confidence: FindingConfidence
  evidence: FindingEvidence[]
  nli: FindingNli[]
  versions: Record<string, string>
}

/** A model's state on a project (SCORING_PLAN §9). */
export interface ModelHistory {
  model: string
  state: 'calibrating' | 'active' | 'retired'
  /** calibration steps: main runs that touched its items */
  steps: number
  /** median and spread of its PR effects in the window; null while it is not calibrated */
  m: number | null
  s: number | null
}

/** One point of a project's history: a main run that touched items, or a scored PR. */
export interface HistoryPoint {
  run_id: string
  commit_sha: string | null
  at: string
  trigger: string
  kind: 'main-step' | 'pr'
  /** docs index per model on a main step, 100 at the project's first scored main run (SCORING_PLAN §7) */
  index: Record<string, number>
  index_combined: number | null
  /** a PR's combined z and docs score */
  z: number | null
  score: number | null
  /** the CUSUM of the merged PRs' Z (SCORING_PLAN §8.1), on the latest scored run of each PR not
   *  closed unmerged (null on the others), and whether it alerted here */
  cusum: number | null
  cusum_alert: boolean
}

/** GET /api/projects/<slug>/score-history (notinspec.db.reads.score_history). */
export interface ScoreHistory {
  project: string
  calibration: 'on' | 'off'
  models: ModelHistory[]
  points: HistoryPoint[]
}
