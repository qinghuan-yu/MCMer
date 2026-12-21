<template>
  <section class="delivery" aria-label="结果与补件">
    <p v-if="loadError" role="alert">{{ loadError }} <button @click="load">重新读取</button></p>
    <p v-else-if="!delivery">正在读取本次交付…</p>
    <ResultReview v-else-if="delivery.result_review && delivery.plan && delivery.confirmation"
      :task-id="taskId" :question="delivery.question" :confirmation="delivery.confirmation"
      :route="delivery.route" :formula="delivery.formula" :review="delivery.result_review" :plan="delivery.plan" :parent-id="delivery.parent_task_id"
      :science="delivery.science" :tool-call="delivery.tool_call"
      :loading="loading || refreshing" @open="emit('open', $event)" @reload="load"
      @budget="(id, next) => emit('budget', id, next)" />
    <template v-else>
      <div v-if="!delivery.confirmation" class="version">
        <strong v-if="delivery.example_mode === 'scripted_repair'">公开真题 · 离线修复示例</strong>
        <strong v-else-if="delivery.example_mode === 'recorded_actions'">公开真题 · 离线回放</strong>
        <strong v-else-if="delivery.offline_example">离线示例 · 零外部模型调用</strong>
        <span>本次任务 {{ taskId }}</span>
        <a v-if="delivery.parent_task_id" :href="'#task/' + encodeURIComponent(delivery.parent_task_id)">
          上一版 {{ delivery.parent_task_id }}
        </a>
      </div>
      <p v-if="delivery.example_note" class="origin">
        {{ delivery.example_note }}
        <a v-if="delivery.source_url" :href="delivery.source_url" target="_blank" rel="noopener noreferrer">查看公开来源 ↗</a>
      </p>
      <template v-if="delivery.confirmation">
        <div v-if="delivery.answers.length && (status === 'completed' || status === 'partial')" class="main-answer">
          <p>{{ delivery.answers[0] }}</p>
          <span v-if="delivery.confirmation.draft.kind === 'regression'">
            x 为 {{ delivery.confirmation.draft.x }}，y 为 {{ delivery.confirmation.draft.y }}。{{ delivery.answers[1] }}
          </span>
          <span v-else-if="delivery.confirmation.draft.kind === 'integer'">{{ delivery.confirmation.draft.sense === 'maximize' ? '最大化' : '最小化' }}
            {{ delivery.confirmation.draft.objective }} · 非负整数</span>
        </div>
        <p class="scope">{{ delivery.confirmation.note }}</p>
        <p v-if="delivery.tool_call" class="scope">
          本次已调用 {{ delivery.tool_call.name }}，用量 {{ delivery.tool_call.total_tokens }} tokens。计算未获完整核验，不能采纳。
        </p>
        <SourceChecks v-if="delivery.confirmation.review" :review="delivery.confirmation.review"
          :resolutions="delivery.confirmation.resolutions ?? []" read-only />
        <div class="recalculate">
          <button type="button" :disabled="loading" @click="emit('remodel', taskId, '')">调整条件重算</button>
          <a v-if="delivery.parent_task_id" :href="'#task/' + encodeURIComponent(delivery.parent_task_id)">查看上一版</a>
        </div>
        <details v-if="delivery.confirmation.draft.kind === 'integer' && delivery.answers.length > 1">
          <summary>约束余量与最优性</summary>
          <p v-for="line in delivery.answers.slice(1)" :key="line">{{ line }}</p>
        </details>
        <details>
          <summary>本次确认条件{{ delivery.confirmation.edited ? '（已调整）' : '' }}</summary>
          <DraftSummary :draft="delivery.confirmation.draft" />
          <template v-if="delivery.confirmation.edited">
            <p>{{ delivery.confirmation.origin === 'ai' ? 'AI' : '本地' }}初始建议</p>
            <DraftSummary :draft="delivery.confirmation.suggestion" />
          </template>
          <p class="version">项目 {{ taskId }}</p>
        </details>
      </template>
      <ul v-else-if="status === 'completed' || status === 'partial'" class="answers">
        <li v-for="(answer, index) in delivery.answers" :key="index">{{ answer }}</li>
      </ul>
      <p v-for="(reason, index) in delivery.missing" :key="index" class="missing">{{ reason }}</p>
      <details v-if="delivery.question">
        <summary>查看题面</summary>
        <p>{{ delivery.question }}</p>
      </details>
      <p v-if="delivery.workspace_sha256">工作区 SHA-256 · {{ delivery.workspace_sha256 }}</p>
      <details v-if="!delivery.offline_example || ['regression', 'missing'].includes(delivery.offline_example)"
        :open="status === 'blocked' || status === 'partial'">
        <summary>{{ delivery.offline_example ? '补充或更换工作簿' : '修改题面或补充数据' }}</summary>
        <div class="remodel">
          <template v-if="delivery.offline_example">
            <p>沿用示例题面。上传的文件将按 observations.xlsx 读取。</p>
            <a href="/api/examples/observations.xlsx" download>下载示例工作簿 observations.xlsx</a>
          </template>
          <template v-else>
            <label>新题面（留空沿用原件）
              <textarea v-model="question" rows="4" :disabled="loading" placeholder="如需改题，请填写完整题面"></textarea>
            </label>
            <p>同名数据表将被替换，未修改的附件沿用上一版。{{ delivery.confirmation ? '新项目会重新提取草稿，需再次确认。' : '在线任务会先显示费用上限，确认启动后才外发题面和数据并计费。' }}</p>
          </template>
          <input type="file" aria-label="补充数据表" :disabled="loading"
            :accept="delivery.offline_example ? '.xlsx' : '.csv,.xlsx'" @change="selectFile" />
          <p v-if="checking">正在本地预览工作簿…</p>
          <p v-if="fileError" role="alert">{{ fileError }}</p>
          <div v-if="preview" class="preview">
            <p>工作表 {{ preview.sheet }} · 共 {{ preview.row_count }} 行观测 · 预览前 {{ preview.rows.length }} 行</p>
            <table>
              <thead><tr><th v-for="column in preview.columns" :key="column">{{ column }}</th></tr></thead>
              <tbody>
                <tr v-for="(row, i) in preview.rows" :key="i">
                  <td v-for="(cell, j) in row" :key="j">{{ cell }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <button :disabled="loading || !canSubmit" @click="submit">
            {{ loading ? '正在处理…' : retryOriginal ? '按原件重新建模' : '补充数据并重新建模' }}
          </button>
          <small>生成关联的新任务，保留本版原件与结果。</small>
        </div>
      </details>
    </template>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import DraftSummary from './DraftSummary.vue'
import SourceChecks from './SourceChecks.vue'
import ResultReview from './ResultReview.vue'
import type { ModelBudget } from './ModelBudgetPanel.vue'
import type { ModelConfirmation, HumanReview, Plan, RouteResult, FormulaResult, ScienceResult, ToolReceipt } from '../modelSheet'

interface Delivery {
  confirmation?: ModelConfirmation
  plan?: Plan
  result_review?: HumanReview
  route?: RouteResult
  formula?: FormulaResult
  science?: ScienceResult
  tool_call?: ToolReceipt
  offline_example: string
  example_mode?: 'scripted_repair' | 'recorded_actions'
  example_note?: string
  source_url?: string
  parent_task_id: string
  question: string
  answers: string[]
  missing: string[]
  workspace_sha256?: string
}

interface Preview {
  sheet: string
  columns: string[]
  row_count: number
  rows: number[][]
}

const props = defineProps<{ taskId: string; status: string; loading: boolean }>()
const emit = defineEmits<{
  remodel: [taskId: string, question: string, file?: File]
  invalidated: [invalid: boolean]
  open: [taskId: string]
  budget: [taskId: string, budget: ModelBudget]
}>()
const delivery = ref<Delivery>()
const loadError = ref('')
const refreshing = ref(false)
const question = ref('')
const file = ref<File>()
const preview = ref<Preview>()
const checking = ref(false)
const fileError = ref('')
const retryOriginal = computed(() => !delivery.value?.offline_example && ['failed', 'cancelled'].includes(props.status) &&
  !file.value && !question.value.trim())
const canSubmit = computed(() => !checking.value && !fileError.value &&
  (delivery.value?.offline_example ? !!preview.value : retryOriginal.value || !!file.value || !!question.value.trim()))

async function load() {
  if (refreshing.value) return
  refreshing.value = true
  loadError.value = ''
  try {
    const response = await fetch('/api/tasks/' + encodeURIComponent(props.taskId) + '/delivery')
    const data = await response.json()
    if (response.status === 409) {
      emit('invalidated', true)
      throw new Error('报告或证据已变化，请重新核验。')
    }
    if (!response.ok) throw new Error(data.detail?.message || data.detail || '无法读取本次交付。')
    emit('invalidated', false)
    delivery.value = data
  } catch (error) {
    delivery.value = undefined
    loadError.value = error instanceof Error ? error.message : '无法读取本次交付。'
  } finally {
    refreshing.value = false
  }
}

onMounted(load)

async function selectFile(event: Event) {
  const selected = (event.target as HTMLInputElement).files?.[0]
  file.value = selected
  preview.value = undefined
  fileError.value = ''
  checking.value = false
  if (!selected || !delivery.value?.offline_example) return
  checking.value = true
  try {
    const body = new FormData()
    body.append('file', selected, 'observations.xlsx')
    const res = await fetch('/api/examples/preview', { method: 'POST', body })
    const data = await res.json()
    if (!res.ok) throw new Error(data.detail || '无法预览，请检查工作表和列名。')
    if (file.value === selected) preview.value = data
  } catch (error) {
    if (file.value === selected) fileError.value = error instanceof Error ? error.message : '工作簿预览失败。'
  } finally {
    if (file.value === selected) checking.value = false
  }
}

function submit() {
  if (!canSubmit.value || props.loading) return
  const workbook = file.value && delivery.value?.offline_example
    ? new File([file.value], 'observations.xlsx', { type: file.value.type })
    : file.value
  emit('remodel', props.taskId, question.value, workbook)
}
</script>

<style scoped>
.delivery {
  margin: 12px auto 20px;
  max-width: 720px;
  text-align: left;
  font-size: 14px;
  line-height: 1.6;
  overflow-wrap: anywhere;
}
.main-answer { background: #eff5ff; border-radius: 10px; padding: 17px 20px; color: #243c63; }
.main-answer p { font-size: clamp(19px, 3vw, 24px); font-weight: 650; color: #143f90; line-height: 1.5; }
.main-answer span { display: block; margin-top: 5px; }
.scope { font-size: 13px; margin: 14px 0; color: #515e71; }
.recalculate { display: flex; flex-wrap: wrap; align-items: center; gap: 16px; margin-bottom: 18px; }
details p { margin-top: 8px; }
.version { display: flex; flex-wrap: wrap; gap: 4px 16px; font-size: 12px; color: #555e71; }
.version strong, a, summary { color: var(--blue); }
.origin { margin: 8px 0; font-size: 13px; color: #4d5462; }
.answers { padding: 0; list-style: none; white-space: pre-wrap; }
.answers li { margin-top: 8px; font-weight: 650; font-size: 16px; }
.missing, [role="alert"] { margin-top: 8px; color: #92400e; }
details { margin-top: 10px; padding-top: 8px; border-top: 1px solid var(--border); }
summary { cursor: pointer; font-weight: 600; }
details > p { white-space: pre-wrap; }
.remodel { display: grid; grid-template-columns: minmax(0, 1fr); gap: 8px; margin-top: 8px; }
textarea { width: 100%; border: 1px solid var(--border); border-radius: 6px; padding: 8px; resize: vertical; }
input { max-width: 100%; }
table { width: 100%; background: var(--bg-input); border-collapse: collapse; }
th, td { border: 1px solid var(--border); padding: 4px 10px; font-variant-numeric: tabular-nums; }
button { padding: 10px 14px; background: var(--blue); color: white; border: 0; border-radius: 7px; cursor: pointer; }
button:disabled { cursor: not-allowed; opacity: .55; }
</style>
