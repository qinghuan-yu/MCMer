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
}
