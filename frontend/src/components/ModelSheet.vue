<template>
  <div class="review">
    <div class="heading">
      <h1>核对模型</h1>
      <span v-if="state" role="status">{{ savedLabel }}</span>
    </div>
    <p v-if="!state && !error" class="loading">正在读取本地材料…</p>
    <template v-if="state && draft">
      <details class="original" open>
        <summary>原题与要求</summary>
        <p tabindex="0">{{ state.question }}</p>
      </details>
      <section class="editor" aria-label="计算条件">
        <div class="mode" role="group" aria-label="模型类型">
          <button :aria-pressed="draft.kind === 'integer'" :disabled="disabled" @click="selectKind('integer')">整数规划</button>
          <button :aria-pressed="draft.kind === 'regression'" :disabled="disabled" @click="selectKind('regression')">一元回归</button>
        </div>
        <div class="body">
          <aside v-if="comparison?.hint" class="unresolved" role="note">{{ comparison.hint }}</aside>
          <template v-if="draft.kind === 'integer'">
            <div class="group">
              <label for="variables">决策变量 <small>均为非负整数，用逗号分隔</small></label>
              <input id="variables" :value="names" @input="setNames" placeholder="x, y" :disabled="disabled" spellcheck="false" />
            </div>
            <div class="group">
              <label for="objective">目标函数</label>
              <div class="row">
                <select aria-label="优化方向" v-model="draft.sense" :disabled="disabled">
                  <option value="">选择方向</option>
                  <option value="maximize">最大化</option>
                  <option value="minimize">最小化</option>
                </select>
                <input id="objective" v-model="draft.objective" :disabled="disabled" placeholder="例如 2x + 3y"
                  maxlength="600" spellcheck="false" />
              </div>
            </div>
            <div class="group">
              <div class="group-head">
                <h2>约束条件</h2>
                <button v-if="!state.locked" class="link" @click="addRow" :disabled="disabled || draft.constraints.length >= 50">＋ 添加约束</button>
              </div>
              <div v-if="!draft.constraints.length" class="empty">请添加约束，为每个变量给出有限范围。</div>
              <div v-for="(_, index) in draft.constraints" :key="index" class="row constraint">
                <input :aria-label="'约束 ' + (index + 1)" v-model="draft.constraints[index]" :disabled="disabled"
                  placeholder="例如 x + 2y <= 8" spellcheck="false" maxlength="600" />
                <button v-if="!state.locked" class="remove" :disabled="disabled" @click="removeRow(index)"
                  :aria-label="'删除约束 ' + (index + 1)">×</button>
              </div>
              <small>可用 ≤、≥、= 或 &lt;=、&gt;=。仅支持线性式，候选点最多 10 万个。</small>
            </div>
          </template>
          <template v-else-if="state.tables.length">
            <div class="group">
              <label for="source-table">数据表</label>
              <select id="source-table" :value="tableIndex" :disabled="disabled" @change="selectTable">
                <option value="-1">请选择表格</option>
                <option v-for="(item, i) in state.tables" :value="i" :key="i">
                  {{ item.filename }} {{ item.sheet && ' / ' + item.sheet }} · {{ item.count }} 行
                </option>
              </select>
            </div>
            <template v-if="table">
              <div class="column-choice">
                <label class="group">自变量 x
                  <select v-model="draft.x" :disabled="disabled" aria-label="自变量">
                    <option value="">请选择列</option>
                    <option v-for="name in table.columns" :key="name" :value="name">{{ name }}</option>
                  </select>
                </label>
                <button class="swap" :disabled="disabled" @click="swap">⇄ 交换</button>
                <label class="group">响应变量 y
                  <select v-model="draft.y" :disabled="disabled" aria-label="响应变量">
                    <option value="">请选择列</option>
                    <option v-for="name in table.columns" :key="name" :value="name">{{ name }}</option>
                  </select>
                </label>
              </div>
              <div class="group">
                <h2>数据预览 <small>前 {{ table.preview.length }} 行，共 {{ table.count }} 行</small></h2>
                <div class="preview" tabindex="0">
                  <table>
                    <thead><tr><th v-for="name in table.columns" :key="name">{{ name }}</th></tr></thead>
                    <tbody>
                      <tr v-for="(row, i) in table.preview" :key="i">
                        <td v-for="(cell, j) in row" :key="j">{{ cell }}</td>
                      </tr>
                    </tbody>
                  </table>
                </div>
                <small>按所选两列的全部观测，用普通最小二乘法拟合带截距直线。数据须为完整数值。</small>
              </div>
            </template>
          </template>
          <div v-else class="empty">
            <h2>没有可选的数据表</h2>
            <p>请上传 CSV 或 XLSX。首行为列名，至少两列，包含 2 至 1,000 对观测。</p>
            <label class="add-data" v-if="!state.locked">
              <input type="file" accept=".csv,.xlsx" :disabled="disabled" @change="addTable" aria-label="添加数据表" />
            </label>
          </div>
          <p v-if="checking" class="required" role="status">正在重新核对原文…</p>
          <p v-else-if="previewError" role="alert">
            {{ previewError }} <button v-if="!stale" class="link" :disabled="busy" @click="scheduleReview">重新核对</button>
          </p>
          <SourceChecks v-else-if="comparison?.items.length" :review="comparison" :resolutions="resolutions"
            :integer="draft.kind === 'integer'" :read-only="state.locked" :disabled="disabled" @update="resolutions = $event" />
          <aside v-else-if="!comparison && state.review_notes?.length" class="unresolved" role="note">
            <h2>本地规则未能核对以下要求</h2>
            <ul tabindex="0"><li v-for="note in state.review_notes" :key="note">{{ note }}</li></ul>
            <p>请对照原题检查。没有写进模型的条件不会参与计算。</p>
          </aside>
          <div class="boundary">
            <p>{{ changeNote }}请核对是否遗漏条件。结果只适用于你确认的模型。</p>
            <button v-if="!state.locked && changed && state.origin === 'local'" class="link" :disabled="disabled" @click="adopt">恢复本地建议</button>
          </div>
        </div>
      </section>

      <details v-if="!state.locked" class="ai" :open="state.ai.status === 'running' || state.origin === 'ai'">
        <summary>AI 辅助填写 <small>可选 · 最多 1 次</small></summary>
        <template v-if="state.ai.status === 'running' || operation === 'suggest'">
          <p role="status">正在生成建议，请勿重复提交。停止后可能需要核对已发生的用量。</p>
          <button class="link" @click="stopSuggestion">停止建议</button>
        </template>
        <template v-else-if="state.origin === 'ai'">
          <DraftSummary :draft="state.suggestion" />
          <p>AI 只提供建议，请对照原题自行判断。</p>
          <button v-if="changed" class="secondary" :disabled="disabled" @click="adopt">采用建议</button>
        </template>
        <p v-else-if="state.ai.status === 'invalid'">返回格式不符合要求，已保留草稿。你可以继续手动填写，不会自动重试。</p>
        <template v-else-if="state.ai.available">
          <p>仅发送题面及补充文字、候选表的文件名、工作表名、列名和行数。表格预览、手填草稿和项目历史不随请求发送。</p>
          <p>{{ state.ai.model }} · {{ state.ai.destination }}</p>
          <p>按服务商计费。本次预留 {{ state.ai.reserved_tokens.toLocaleString() }} tokens，按最高单价估算 {{ state.ai.reserved_cny }} 元。</p>
          <p v-if="budget">任务上限为 {{ budget.max_cny }} 元、{{ budget.max_tokens.toLocaleString() }} tokens 和 {{ budget.max_seconds }} 秒。</p>
          <button class="secondary" :disabled="disabled" @click="requestSuggestion">确认发送并获取建议</button>
        </template>
        <p v-else>{{ state.ai.reason }}</p>
        <button v-if="state.ai.status === 'unused' && !state.ai.available" class="link" @click="load" :disabled="disabled || dirty">刷新配置</button>
      </details>
      <ModelBudgetPanel v-if="budget?.calls_total" :budget="budget" :task-id="taskId" status="review" />
      <p v-if="state.locked && !state.confirmed" role="alert">原件或条件有变化，确认已失效。请返回编辑并重新核对。</p>
    </template>
    <p v-if="error || pendingError" role="alert">{{ error || pendingError }}</p>
    <p v-else-if="requiredInput && !disabled" class="required" role="status">{{ requiredInput }}</p>
    <p v-else-if="missing && !disabled && !checking" class="required" role="status">还有 {{ missing }} 条原文需要核对。</p>
    <div class="actions">
      <button class="link" @click="$emit('back')" :disabled="busy">返回项目</button>
      <button v-if="!state || stale" @click="load" class="secondary" :disabled="busy">重新读取</button>
      <template v-else-if="draft">
        <button v-if="state.locked" class="secondary" :disabled="busy" @click="unlock">返回编辑</button>
        <button v-else class="secondary" :disabled="disabled || !dirty" @click="save">保存草稿</button>
        <button class="primary" :disabled="busy || !canStart" @click="confirm">
          {{ state.confirmed ? '开始计算' : '确认并计算' }}
        </button>
      </template>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onBeforeUnmount, ref, watch } from 'vue'
import type { Draft, Resolution, SheetState, SourceReview, TableSample } from '../modelSheet'
import DraftSummary from './DraftSummary.vue'
import ModelBudgetPanel, { type ModelBudget } from './ModelBudgetPanel.vue'
import SourceChecks from './SourceChecks.vue'

const props = defineProps<{ taskId: string; pendingError: string; budget: ModelBudget | null }>()
const emit = defineEmits<{
  start: [taskId: string]
  refresh: [taskId: string]
  dirty: [modified: boolean]
  back: []
  budget: [taskId: string, next: ModelBudget]
}>()
const url = '/api/tasks/' + encodeURIComponent(props.taskId)
const state = ref<SheetState>()
const draft = ref<Draft>()
const comparison = ref<SourceReview>()
const resolutions = ref<Resolution[]>([])
const checking = ref(false)
const previewError = ref('')
const missing = computed(() => comparison.value?.items.filter(item => item.status === 'pending' &&
  !resolutions.value.some(r => r.id === item.id && r.key === comparison.value?.key &&
    (r.action === 'link' ? item.allowed.includes(r.target) : !!r.reason.trim()))).length ?? 0)
const names = ref('')
const error = ref('')
const stale = ref(false)
const operation = ref('')
const busy = computed(() => !!operation.value || state.value?.ai.status === 'running')
const disabled = computed(() => busy.value || !!state.value?.locked || stale.value)
const changed = computed(() => JSON.stringify(draft.value) !== JSON.stringify(state.value?.suggestion))
const edited = computed(() => !!state.value && JSON.stringify(draft.value) !== JSON.stringify(state.value.draft))
const dirty = computed(() => edited.value || JSON.stringify(resolutions.value) !== JSON.stringify(state.value?.resolutions ?? []))
const savedLabel = computed(() => {
  if (operation.value) return operation.value === 'suggest' ? '正在请求建议' : '正在处理…'
  if (state.value?.confirmed) return '已确认，尚未启动'
  if (stale.value) return '版本已改变'
  return dirty.value ? '草稿未保存' : '项目已保存'
})
const changeNote = computed(() => changed.value ? '模型与初始建议不同。' :
  state.value?.origin === 'ai' ? '内容来自 AI 建议。' : '内容由本地规则提取。')
const tableIndex = computed(() => {
  const current = draft.value
  if (!state.value || current?.kind !== 'regression') return -1
  return state.value.tables.findIndex(t => current.filename === t.filename && current.sheet === t.sheet)
})
const table = computed(() => state.value?.tables[tableIndex.value])
const requiredInput = computed(() => {
  const item = draft.value
  if (!item) return ''
  if (item.kind === 'regression') {
    if (!table.value) return state.value?.tables.length ? '请选择数据表。' : '请先添加数据表。'
    if (!table.value.columns.includes(item.x) || !table.value.columns.includes(item.y)) return '请选择自变量和响应变量。'
    if (item.x === item.y) return '请选择两个不同的列。'
    return ''
  }
  if (!item.variables.length) return '请填写决策变量。'
  if (!item.sense) return '请选择最大化或最小化。'
  if (!item.objective.trim()) return '请填写目标函数。'
  if (!item.constraints.length) return '请至少添加一条约束。'
  if (item.constraints.some(row => !row.trim())) return '请填写或删除空白约束。'
  return ''
})
const canStart = computed(() => state.value?.locked ? state.value.confirmed :
  !!draft.value && !requiredInput.value && !checking.value && !previewError.value && !missing.value && !stale.value)

function resetDraft(value: Draft) {
  draft.value = JSON.parse(JSON.stringify(value))
  names.value = value.kind === 'integer' ? value.variables.join(', ') : ''
}
function setNames(event: Event) {
  names.value = (event.target as HTMLInputElement).value
  if (draft.value?.kind === 'integer') draft.value.variables = names.value.split(/[\s,，、]+/).filter(Boolean)
}
function addRow() {
  if (draft.value?.kind === 'integer') draft.value.constraints.push('')
}
function removeRow(index: number) {
  if (draft.value?.kind === 'integer') draft.value.constraints.splice(index, 1)
}
function blankLine(choice?: TableSample): Draft {
  return { kind: 'regression', filename: choice?.filename || '', sheet: choice?.sheet || '', x: '', y: '' }
}
const alternate: Partial<Record<Draft['kind'], Draft>> = {}
function selectKind(kind: Draft['kind']) {
  if (!draft.value || draft.value.kind === kind || !state.value) return
  alternate[draft.value.kind] = draft.value
  const tables = state.value.tables
  const empty: Draft = kind === 'integer'
    ? { kind, variables: [], sense: '', objective: '', constraints: [''] }
    : blankLine(tables.length === 1 ? tables[0] : undefined)
  resetDraft(alternate[kind] ?? (state.value.suggestion.kind === kind ? state.value.suggestion : empty))
  error.value = ''
}
function selectTable(event: Event) {
  resetDraft(blankLine(state.value?.tables[Number((event.target as HTMLSelectElement).value)]))
}
function swap() {
  const item = draft.value
  if (item?.kind === 'regression') [item.x, item.y] = [item.y, item.x]
}
function adopt() {
  if (!state.value || (dirty.value && !window.confirm('使用建议替换当前未保存的条件？'))) return
  resetDraft(state.value.suggestion)
  error.value = ''
}

let active = true
let poll: number | undefined
let timer: number | undefined
let generation = 0
function cancelPreview() {
  generation++
  if (timer !== undefined) window.clearTimeout(timer)
  timer = undefined
  checking.value = false
  previewError.value = ''
}
function scheduleReview() {
  cancelPreview()
  const previous = state.value
  if (!previous?.review || previous.locked || !active) return
  if (!edited.value) {
    comparison.value = previous.review
    resolutions.value = previous.resolutions ?? []
    return
  }
  resolutions.value = []
  comparison.value = undefined
  checking.value = true
  const current = generation
  const body = JSON.stringify({ source_digest: previous.source_digest, version: previous.version, draft: draft.value })
  timer = window.setTimeout(async () => {
    if (current !== generation) return
    try {
      const response = await fetch(url + '/model-sheet/review', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body,
      })
      const data = await response.json()
      if (current !== generation) return
      if (!response.ok) {
        stale.value = response.status === 409
        throw new Error(typeof data.detail === 'string' ? data.detail : '请检查字段长度和数量。')
      }
      comparison.value = data
    } catch (err) {
      if (current === generation) previewError.value = err instanceof Error ? err.message : '核对未完成。'
    } finally {
      if (current === generation) checking.value = false
    }
  }, 240)
}
watch(() => JSON.stringify(draft.value), () => {
  if (state.value?.review && !state.value.locked) {
    error.value = ''
    scheduleReview()
  }
})
function review(payload: SheetState) {
  cancelPreview()
  state.value = payload
  comparison.value = payload.review
  resolutions.value = payload.resolutions ?? []
  resetDraft(payload.draft)
  stale.value = false
  if (payload.ai.status === 'running' && active) {
    poll = window.setTimeout(() => load(), 1800)
  }
}

async function call(action: '' | 'save' | 'edit' | 'confirm' | 'suggest') {
  if (operation.value || !active) return false
  operation.value = action || 'load'
  error.value = ''
  try {
    const previous = state.value
    const body = action && previous ? {
      source_digest: previous.source_digest, version: previous.version,
      ...(['confirm', 'save'].includes(action) ? { draft: draft.value } : {}),
      ...(['confirm', 'save'].includes(action) && resolutions.value.length ? { resolutions: resolutions.value } : {}),
      ...(['confirm', 'suggest'].includes(action) ? { confirm: true } : {}),
    } : undefined
    const suffix = !action || action === 'save' ? '' : '/' + action
    const res = await fetch(url + '/model-sheet' + suffix, body ? {
      method: action === 'save' ? 'PUT' : 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    } : undefined)
    const data = await res.json()
    if (!active) return false
    if (!res.ok) {
      stale.value = res.status === 409
      if (action === 'suggest' || previous?.ai.status === 'running') emit('refresh', props.taskId)
      throw new Error(typeof data.detail === 'string' ? data.detail : '请检查模型字段、长度和数量。')
    }
    review(data)
    if (action === 'suggest' || previous?.ai.status === 'running') {
      const detail = await fetch(url).then(res => res.json())
      if (detail.model_budget && active) emit('budget', props.taskId, detail.model_budget)
    }
    return true
  } catch (err) {
    error.value = err instanceof Error ? err.message : '暂时无法连接工作台，请重新读取。'
    return false
  } finally {
    operation.value = ''
  }
}

async function load() {
  if (dirty.value && !window.confirm('重新读取会放弃本页未保存的修改，是否继续？')) return
  await call('')
}
const save = () => call('save')
const unlock = () => call('edit')
async function confirm() {
  if (!canStart.value || busy.value || stale.value) return
  if (!state.value?.confirmed && !await call('confirm')) return
  if (state.value?.confirmed && active) emit('start', props.taskId)
}
async function requestSuggestion() {
  if (!state.value?.ai.available || disabled.value) return
  if (dirty.value && !await save()) return
  await call('suggest')
}
async function stopSuggestion() {
  if (!window.confirm('确认中止本次建议？已经发生的用量将保留。')) return
  try {
    await fetch(url, { method: 'DELETE' })
    if (active) emit('refresh', props.taskId)
  } catch {
    error.value = '未确认请求已停止，请从项目查看最新状态。'
  }
}
async function addTable(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file || !state.value || disabled.value) return
  const body = new FormData()
  body.append('sheet_revision', JSON.stringify({ source_digest: state.value.source_digest, version: state.value.version }))
  body.append('file', file)
  body.append('purpose', 'supplementary_data')
  operation.value = 'upload'
  try {
    const res = await fetch(url + '/upload', { method: 'POST', body })
    if (!res.ok) {
      stale.value = res.status === 409
      throw new Error((await res.json()).detail || '上传失败。')
    }
  } catch (err) {
    error.value = err instanceof Error ? err.message : '无法上传文件。'
    return
  } finally {
    operation.value = ''
  }
  if (await call('')) selectKind('regression')
}
function guard(event: BeforeUnloadEvent) {
  if (!dirty.value) return
  event.preventDefault()
  event.returnValue = ''
}
watch(dirty, value => emit('dirty', value))
onMounted(() => {
  window.addEventListener('beforeunload', guard)
  void load()
})
onBeforeUnmount(() => {
  active = false
  cancelPreview()
  if (poll !== undefined) window.clearTimeout(poll)
  window.removeEventListener('beforeunload', guard)
})
</script>

<style scoped>
.review { max-width: 750px; margin: 8px auto; color: var(--text); font-size: 14px; line-height: 1.65; overflow-wrap: anywhere; }
.heading, .row, .mode, .actions, .group-head, .boundary { display: flex; gap: 10px; align-items: center; }
.heading, .group-head, .boundary { justify-content: space-between; }
.heading { margin-bottom: 18px; }
h1 { font-size: 27px; line-height: 1.3; }
h2, label { font-size: 15px; font-weight: 600; }
small, .heading span, .empty, .boundary { color: var(--muted); font-size: 13px; font-weight: 400; }
label small, summary small, h2 small { margin-left: 6px; }
.original { margin-bottom: 16px; padding: 12px 18px; background: #ebf0f9; border-radius: 10px; }
summary { cursor: pointer; color: var(--blue); font-weight: 600; }
.original p { font-size: 14px; margin-top: 6px; white-space: pre-wrap; max-height: 20vh; overflow-y: auto; }
.editor { background: white; border-radius: 14px; border: 1px solid var(--line); box-shadow: var(--shadow-sm); }
.mode { padding: 0 24px; border-bottom: 1px solid var(--line); gap: 26px; }
.mode button { padding: 14px 0 11px; border-bottom: 3px solid transparent; color: var(--muted); }
.mode button[aria-pressed=true] { color: var(--blue); border-color: var(--blue); }
.body { display: grid; gap: 17px; padding: 20px 24px; grid-template-columns: minmax(0, 1fr); }
.group { display: grid; gap: 7px; min-width: 0; grid-template-columns: minmax(0, 1fr); }
.row input { flex: 1; }
.row select { width: auto; }
button {
  color: var(--blue); font-weight: 550; cursor: pointer; background: transparent;
  border: none; min-height: 32px; white-space: nowrap;
}
button:disabled { cursor: not-allowed; opacity: .55; }
button.link:hover:not(:disabled) { text-decoration: underline; }
input, select {
  min-width: 0; width: 100%; height: 41px; background: #fff; color: var(--text);
  border: 1px solid #c9d2e0; border-radius: 7px; font-size: 15px; font-weight: 450; padding: 6px 12px;
}
input { font-family: Consolas, 'Microsoft YaHei', monospace; }
input:disabled, select:disabled { background: #f4f7fb; color: #475871; }
input:focus, select:focus { outline: none; border-color: #7395d1; box-shadow: 0 0 0 3px #e4ecfa; }
.remove { font-size: 22px; color: var(--muted); width: 36px; border-radius: 6px; height: 38px; }
.remove:hover { background: #fff0ed; color: #b53d20; }
.unresolved { padding: 12px 15px; background: #fff6e5; border-radius: 8px; color: #85430d; }
.unresolved ul { max-height: 8em; overflow-y: auto; margin: 4px 0; padding-left: 18px; }
.unresolved p { font-size: 13px; }
.boundary { border-top: 1px solid var(--line); padding-top: 14px; flex-wrap: wrap; }
.column-choice { display: grid; grid-template-columns: minmax(0,1fr) auto minmax(0,1fr); gap: 16px; align-items: end; }
.swap { height: 41px; }
.preview { min-width: 0; overflow-x: auto; border: 1px solid var(--line); border-radius: 8px; }
table { width: 100%; border-collapse: collapse; text-align: left; font-variant-numeric: tabular-nums; }
td, th { padding: 5px 14px; white-space: nowrap; }
th { background: #f3f6fb; font-weight: 600; }
td { border-top: 1px solid var(--line); }
.add-data { display: block; margin-top: 12px; }
.ai { margin: 12px 0; padding: 8px 4px; }
.ai p, .ai button { margin-top: 8px; }
.ai p { color: #42516a; }
.actions { flex-wrap: wrap; margin-top: 16px; }
.actions .link { margin-right: auto; }
.primary, .secondary { border-radius: 8px; padding: 10px 18px; line-height: 1.5; border: 1px solid var(--blue); }
.primary { color: white; background: var(--blue); }
.primary:hover:not(:disabled) { background: var(--blue-dark); }
.secondary { background: white; border-color: #d1dbea; }
.required { color: var(--muted); margin-top: 8px; }
[role="alert"] { color: #a33017; margin-top: 12px; }
@media (max-width: 600px) {
  .review { margin-top: 2px; }
  h1 { font-size: 23px; }
  .body { padding: 14px; gap: 14px; }
  .mode { padding: 0 14px; }
  .column-choice { gap: 7px; }
  .actions { gap: 7px; }
  .primary, .secondary { padding: 10px; }
  input, select { padding-inline: 8px; font-size: 16px; }
  .original { padding: 10px 14px; }
  .row { gap: 6px; }
  .remove { width: 28px; }
}
</style>
