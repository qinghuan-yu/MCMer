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

export type Draft = IntegerDraft | LineDraft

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
  question: string
  review_notes: string[]
  review: SourceReview
  resolutions: Resolution[]
  tables: TableSample[]
  draft: Draft
  locked: boolean
  confirmed: boolean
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
