export interface IntegerDraft {
  kind: 'integer'
  variables: string[]
  sense: 'maximize' | 'minimize' | ''
  objective: string
  constraints: string[]
}

export interface LineDraft {
  kind: 'regression'
  filename: string
  sheet: string
  x: string
  y: string
}

export interface RouteDraft {
  kind: 'route'
  filename: string
  sheet: string
  tail: string
  head: string
  weight: string
  capacity: string
  start: string
  end: string
  unit: string
}

export interface FormulaDraft extends Omit<LineDraft, 'kind'> {
  kind: 'formula'
  equations: string
  grid: string
  bounds: string
  points: string
}

export interface ScienceDraft {
  kind: 'numpy'
  filename: string
  sheet: string
  bindings: { name: string; column: string }[]
  code: string
  outputs: string[]
}

export interface ScienceResult {
  kind: 'numpy_steps'
  columns: Record<string, number[]>
  steps: { name: string; expression: string; inputs: string[]; value: number | number[] }[]
  outputs: string[]
}

export interface ToolReceipt {
  name: string
  model: string
  number: number
  total_tokens: number
  nodes: string[]
  versions: string[]
  arguments: { operators: string[] }
  status: string
  execution_sha256: string
  request_sha256: string
}

export type Draft = IntegerDraft | LineDraft | RouteDraft | FormulaDraft | ScienceDraft

export interface Plan {
  key: string
  source_digest: string
  origin: 'local' | 'ai'
  feedback: string
  understanding: string
  assumptions: string[]
  approaches: string[]
  method: string
  steps: string[]
  checks: string[]
  questions: string[]
  draft: Draft | null
  ready: boolean
  reason: string
  scope: string
}

export type Fact = 'answer' | 'method' | 'calculation' | 'verification' | 'limits'

export interface HumanReview {
  key: string
  origin: 'local' | 'ai'
  status: 'pending' | 'accepted' | 'returned'
  feedback: string
  next_task_id: string
  recorded_at: string
  insight: string
  question: string
  order: Fact[]
  facts: Record<Fact, string>
}

export interface RouteResult {
  filename: string
  sheet: string
  unit: string
  path: string[]
  legs: { from: string; to: string; weight: number; row: number }[]
  total: number
}

export interface FormulaResult {
  kind: 'additive_formula'
  selected: number | null
  parameters: Record<string, number>
  rank: number
  x: number[]
  observed: number[]
  predicted: number[]
  residuals: number[]
  components: Record<string, number[]>
  points: { x: number; values: Record<string, number> }[]
  metrics: { rmse: number; mae: number; max_abs_residual: number }
  baseline_metrics: { rmse: number; max_abs_residual: number }
  scores: { k: number; rmse: number }[]
}

export interface SourceCheck {
  id: number
  source: string
  field: string
  expected: string
  current: string
  status: 'matched' | 'adjusted' | 'pending'
  allowed: string[]
}

export interface SourceReview {
  key: string
  items: SourceCheck[]
  targets: string[]
  hint: string
  formula_preview?: Pick<Plan, 'ready' | 'reason' | 'scope'>
  science_preview?: Pick<Plan, 'ready' | 'reason' | 'scope'>
}

export type Resolution = { id: number; key: string } & (
  { action: 'link'; target: string } | { action: 'exclude'; reason: string }
)

export interface TableSample {
  filename: string
  sheet: string
  columns: string[]
  count: number
  preview: string[][]
}

export interface SheetState {
  source_digest: string
  version: number
  plan?: Plan
  return_feedback?: string
  question: string
  review_notes: string[]
  review: SourceReview
  resolutions: Resolution[]
  tables: TableSample[]
  draft: Draft
  locked: boolean
  confirmed: boolean
  agent_execution?: boolean
  suggestion: Draft
  origin: 'local' | 'ai'
  ai: {
    status: 'unused' | 'running' | 'invalid' | 'returned'
    available: boolean
    reason: string
    model: string
    destination: string
    reserved_tokens: number
    reserved_cny: string | null
  }
}

export interface ModelConfirmation {
  draft: Draft
  suggestion: Draft
  origin: 'local' | 'ai'
  edited: boolean
  note: string
  review?: SourceReview
  resolutions?: Resolution[]
}
