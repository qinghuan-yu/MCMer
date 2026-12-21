<template>
  <article class="review" aria-label="结果复核">
    <header>
      <h2>答案与计算过程</h2>
      <a :href="url + '/calculation.md?key=' + encodeURIComponent(review.key)"
        :download="taskId + '-calculation.md'">下载计算报告 MD</a>
      <span :class="review.status">{{ labels[review.status] }}</span>
    </header>
    <FormulaResults v-if="formula" :result="formula" :task-id="taskId" />
    <ScienceResults v-else-if="science && confirmation.draft.kind === 'numpy'"
      :result="science" :draft="confirmation.draft" :task-id="taskId" />
    <p v-else class="answer">{{ review.facts.answer }}</p>
    <details v-if="toolCall" class="tool-receipt">
      <summary>AI 工具调用已核对 · 第 {{ toolCall.number }} 次请求 · {{ toolCall.total_tokens }} tokens</summary>
      <p>{{ toolCall.model }} 调用 <code>{{ toolCall.name }}</code>，数值由工作区内的工具计算。</p>
      <p v-for="(name, i) in toolCall.arguments.operators" :key="toolCall.nodes[i]">
        {{ toolCall.nodes[i] }} → <code>{{ name }}</code> v{{ toolCall.versions[i] }}
      </p>
      <p>请求摘要　<code>{{ toolCall.request_sha256 }}</code></p>
      <p>执行摘要　<code>{{ toolCall.execution_sha256 }}</code></p>
      <p>在工作区 code/tool_call.json 和 execution_manifest.json 中核对。</p>
    </details>
    <p v-else-if="science" class="reminder">由本机直接执行本版计算步骤，未请求模型调用工具。</p>
    <dl>
      <template v-for="name in review.order.slice(1)" :key="name">
        <dt>{{ headings[name] }}</dt>
        <dd v-if="name === 'calculation' && route">
          <ol aria-label="路径分段">
            <li v-for="(leg, index) in route.legs" :key="index">
              <span class="edge">{{ leg.from }} → {{ leg.to }}</span>
              <small>{{ route.filename }} {{ route.sheet }} 第 {{ leg.row }} 行</small>
              <strong>{{ leg.weight }} {{ route.unit }}</strong>
            </li>
          </ol>
        </dd>
        <dd v-else>{{ review.facts[name] }}</dd>
      </template>
    </dl>
    <aside v-if="review.origin === 'ai'">
      <strong>AI 解读与提问 · 未核验</strong>
      <p>{{ review.insight }}</p>
      <p>{{ review.question }}</p>
    </aside>
    <details>
      <summary>查看原题与已确认方案</summary>
      <p>{{ question }}</p>
      <h3>{{ plan.origin === 'ai' ? 'AI 方案' : '本地方案' }}</h3>
      <p>{{ plan.understanding }}</p>
      <p>{{ plan.method }}</p>
      <p v-for="(item, index) in plan.assumptions" :key="index">{{ item }}</p>
      <p v-if="plan.feedback">修改意见　{{ plan.feedback }}</p>
      <DraftSummary :draft="confirmation.draft" />
      <p v-if="confirmation.note">{{ confirmation.note }}</p>
    </details>
    <SourceChecks v-if="confirmation.review" :review="confirmation.review"
      :resolutions="confirmation.resolutions ?? []" read-only />
    <p class="reminder">计算核验只覆盖已确认条件。请核对假设、单位和遗漏的要求。</p>
    <section v-if="review.status === 'pending'" class="choice">
      <label for="feedback">复核意见</label>
      <textarea id="feedback" aria-label="复核意见" v-model="feedback" rows="2" maxlength="1500" :disabled="busy"
        placeholder="采纳时可留空。退回时请写明需要修改的条件。" />
      <div class="actions">
        <ReviewRequest label="请 AI 解读" :task-id="taskId" operation-path="/result-review/explain"
          :request="{ key: review.key, feedback }" :disabled="busy || loading"
          @inspecting="inspecting = $event" @sending="explaining = $event" @received="explained" @failed="failed"
          @budget="(id, next) => emit('budget', id, next)" />
        <button type="button" :disabled="decisionDisabled || !feedback.trim()" @click="decide('return')">退回改方案</button>
        <button type="button" class="accept" :disabled="decisionDisabled" @click="decide('accept')">采纳结果</button>
      </div>
    </section>
    <section v-else class="decision">
      <p v-if="review.feedback">复核意见　{{ review.feedback }}</p>
      <p v-if="review.recorded_at" class="reminder">{{ new Date(review.recorded_at).toLocaleString('zh-CN') }}</p>
      <a v-if="review.status === 'accepted'" :href="url + '/review.md'" :download="taskId + '-review.md'">下载复核记录 MD</a>
      <button v-else-if="review.next_task_id" @click="emit('open', review.next_task_id)">查看修订版</button>
    </section>
    <p v-if="error" role="alert">{{ error }}</p>
    <a v-if="parentId" :href="'#task/' + encodeURIComponent(parentId)">查看上一版</a>
  </article>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import type { Fact, ModelConfirmation, Plan, HumanReview, RouteResult, FormulaResult, ScienceResult, ToolReceipt } from '../modelSheet'
import type { ModelBudget } from './ModelBudgetPanel.vue'
import ReviewRequest from './ReviewRequest.vue'
import DraftSummary from './DraftSummary.vue'
import SourceChecks from './SourceChecks.vue'
import FormulaResults from './FormulaResults.vue'
import ScienceResults from './ScienceResults.vue'

const props = defineProps<{
  taskId: string
  parentId?: string
  question: string
  review: HumanReview
  plan: Plan
  confirmation: ModelConfirmation
  route?: RouteResult
  formula?: FormulaResult
  science?: ScienceResult
  toolCall?: ToolReceipt
  loading: boolean
}>()
const emit = defineEmits<{
  open: [taskId: string]
  reload: []
  budget: [taskId: string, budget: ModelBudget]
}>()
const headings: Record<Fact, string> = {
  answer: '答案', method: '计算方法', calculation: '计算过程', verification: '核验依据', limits: '适用范围',
}
const labels = { pending: '待复核', accepted: '已采纳', returned: '已退回' }
const url = '/api/tasks/' + encodeURIComponent(props.taskId)
const saving = ref(false)
const explaining = ref(false)
const inspecting = ref(false)
const busy = computed(() => saving.value || explaining.value)
const decisionDisabled = computed(() => busy.value || props.loading || inspecting.value)
const feedback = ref('')
const error = ref('')
let active = true
onBeforeUnmount(() => { active = false })

function explained() {
  error.value = ''
  feedback.value = ''
  emit('reload')
}
function failed(message: string, status: number) {
  error.value = message
  if (status !== 422) emit('reload')
}
async function decide(action: 'accept' | 'return') {
  if (decisionDisabled.value || props.review.status !== 'pending' ||
    (action === 'return' && !feedback.value.trim())) return
  saving.value = true
  error.value = ''
  try {
    const response = await fetch(url + '/result-review', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ key: props.review.key, action, feedback: feedback.value.trim(), confirm: true }),
    })
    const data = await response.json()
    if (!active) return
    if (!response.ok) {
      failed(typeof data.detail === 'string' ? data.detail : '未保存复核意见，请重新核对。', response.status)
    } else if (data.status === 'returned' && data.next_task_id) {
      emit('open', data.next_task_id)
    } else {
      emit('reload')
    }
  } catch {
    if (active) failed('没有收到复核回执，正在读取已保存的状态。', 0)
  } finally {
    saving.value = false
  }
}
</script>

<style scoped>
.tool-receipt code { font-size: 13px; overflow-wrap: anywhere; }
.review { color: var(--text); font-size: 14px; line-height: 1.7; }
header, .actions, li, .decision { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; }
header { justify-content: space-between; }
h2 { font-size: 19px; font-weight: 650; }
header span { color: #935310; font-weight: 600; }
header .accepted { color: #09714a; }
.answer { font-size: clamp(18px, 3vw, 23px); font-weight: 650; padding: 13px 16px; border-radius: 9px;
  line-height: 1.5; margin: 10px 0 16px; background: #edf4ff; color: #173f88; }
dl { display: grid; grid-template-columns: 5em minmax(0,1fr); gap: 12px 14px; }
dt, h3, label { font-weight: 600; font-size: 14px; }
dd, p { white-space: pre-wrap; margin: 0; }
ol { list-style: none; padding: 0; }
li { padding: 5px 0; border-bottom: 1px solid var(--line); gap: 4px 16px; }
li:first-child { padding-top: 0; }
li strong { margin-left: auto; font-variant-numeric: tabular-nums; }
.edge { font-weight: 600; color: var(--blue); }
small, .reminder { color: var(--muted); font-size: 13px; }
.reminder { margin: 9px 0; }
details { border-top: 1px solid var(--line); margin-top: 15px; padding-top: 10px; }
details p, details h3 { margin-top: 8px; }
summary, a { cursor: pointer; color: var(--blue); font-weight: 600; }
aside { padding: 12px 16px; border-radius: 8px; background: #f4f6fb; margin-top: 14px; }
textarea { width: 100%; padding: 10px 12px; font-size: 14px; border: 1px solid #cbd6e5; border-radius: 8px;
  color: inherit; display: block; resize: vertical; line-height: 1.5; margin: 6px 0 10px; }
.actions { justify-content: flex-end; }
.actions > div { margin-right: auto; }
button { min-height: 38px; border: 1px solid #cbd6e5; background: white; padding: 7px 14px;
  border-radius: 8px; color: var(--blue); cursor: pointer; font-size: 14px; font-weight: 600; }
button:hover:not(:disabled) { border-color: var(--blue); }
button:disabled { cursor: not-allowed; opacity: .55; }
.accept { background: var(--blue); color: white; }
[role=alert] { color: #a33017; margin-top: 10px; }
@media (max-width: 560px) {
  dl { grid-template-columns: minmax(0,1fr); gap: 4px; }
  dt:not(:first-child) { margin-top: 7px; }
  li small { order: 3; width: 100%; }
  textarea { font-size: 16px; }
  .actions { gap: 7px; }
}
</style>
