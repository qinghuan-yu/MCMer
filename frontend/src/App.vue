<template>
  <div class="page" :class="'view-' + currentView">
    <header class="header">
      <div class="header-inner">
        <button class="brand" aria-label="MCMer 新建模型" @click="switchView('new')">
          <svg width="33" height="32" viewBox="0 0 33 32" fill="none" aria-hidden="true">
            <path d="M3 25 10 7l6.5 14L23 7l7 18" stroke="currentColor" stroke-width="4" stroke-linejoin="round"/>
            <path d="M3 25h27" stroke="currentColor" stroke-width="1.6" opacity=".45"/>
          </svg>
          MCMer
        </button>
        <nav class="nav" aria-label="主导航">
          <button :aria-current="currentView === 'new' ? 'page' : undefined" @click="switchView('new')">新建</button>
          <button :aria-current="['history','paper','running'].includes(currentView) ? 'page' : undefined" @click="switchView('history')">项目</button>
          <button :aria-current="currentView === 'settings' ? 'page' : undefined" @click="switchView('settings')">设置</button>
        </nav>
      </div>
    </header>
    <main class="view-shell">
      <Transition name="view-fade" mode="out-in">
        <section :key="currentView" class="view-stage">
          <section v-if="currentView === 'new'" class="new-task" data-layout-anchor="new-panel">
            <h1>要解决什么问题？</h1>
            <p class="intro">和 AI 商讨方案，或填写已有的计算步骤。审核后在本机计算，逐步复核结果。AI 请求逐次确认计费。</p>
            <TaskInput @submit="handleSubmit" :loading="busy" />
            <section class="examples" aria-label="可编辑例题">
              <h2>试一个本地示例</h2>
              <div class="quick-examples">
                <button class="science-example" :disabled="busy" @click="tryExample('numpy')">
                  <svg viewBox="0 0 24 24" fill="none" aria-hidden="true">
                    <path d="M3 3v18h18M5 16l4-6 5 3 6-9M9 10v8m5-5v5m6-14v14" />
                  </svg>
                  <span><strong>用 NumPy 算电能</strong><small>从电压和电流算出功率，逐行核对积分结果</small></span>
                  <span class="arrow" aria-hidden="true">→</span>
                </button>
                <button :disabled="busy" @click="tryExample('formula')">
                  <svg viewBox="0 0 24 24" fill="none" aria-hidden="true">
                    <path d="M3 4v17h18M6 16l7-10 8 5M6 18l15-4" />
                    <circle cx="13" cy="6" r="2" fill="white" />
                  </svg>
                  <span><strong>试算分段公式</strong><small>估计折点，核对各分量和残差</small></span>
                  <span class="arrow" aria-hidden="true">→</span>
                </button>
                <button :disabled="busy" @click="tryExample('route')">
                  <svg viewBox="0 0 24 24" fill="none" aria-hidden="true">
                    <path d="M5 11 10 5m4 0 5 6m0 3-5 5m-4 0-5-5" />
                    <circle cx="4" cy="12.5" r="2" /><circle cx="12" cy="4" r="2" />
                    <circle cx="20" cy="12.5" r="2" /><circle cx="12" cy="20" r="2" />
                  </svg>
                  <span><strong>试算最短路</strong><small>比较最快和最短的路线</small></span>
                  <span class="arrow" aria-hidden="true">→</span>
                </button>
                <button :disabled="busy" @click="tryExample('integer')">
                  <svg viewBox="0 0 24 24" fill="none" aria-hidden="true">
                    <path d="M4 3v17h17M5 7l8 2 6 9M8 16h3v-3h4v-3" />
                    <circle cx="15" cy="10" r="1.5" />
                  </svg>
                  <span><strong>试算整数规划</strong><small>调整约束，比较最优解</small></span>
                  <span class="arrow" aria-hidden="true">→</span>
                </button>
                <button :disabled="busy" @click="tryExample('regression')">
                  <svg viewBox="0 0 24 24" fill="none" aria-hidden="true">
                    <path d="M4 3v17h17M7 16 21 5" />
                    <circle cx="9" cy="10" r="1" /><circle cx="16" cy="13" r="1" /><circle cx="16" cy="5" r="1" />
                  </svg>
                  <span><strong>试算一元回归</strong><small>用 11 对观测拟合直线</small></span>
                  <span class="arrow" aria-hidden="true">→</span>
                </button>
              </div>
            </section>
            <details class="other-tools">
              <summary>离线示例与真题回放</summary>
              <div class="replay-heading">
                <button :aria-pressed="!publicCases" @click="publicCases = false">入门练习</button>
                <button :aria-pressed="publicCases" @click="publicCases = true">公开真题</button>
              </div>
              <p v-if="publicCases">三题原实测均阻断。前两题离线回放原模型动作，国赛题由脚本补全建模和模拟审核。</p>
              <p v-else>固定原件与建模步骤，在本机复算。不会提交输入框中的内容。</p>
              <div class="replays">
                <button v-for="example in publicCases ? publicExamples : examples" :key="example.id"
                  :disabled="busy" @click="runExample(example.id)">
                  <strong>{{ example.title }}</strong>
                  <small>{{ example.description }}</small>
                </button>
              </div>
              <a v-if="!publicCases" href="/api/examples/observations.xlsx" download>下载示例工作簿 observations.xlsx</a>
            </details>
          </section>

          <section v-else-if="currentView === 'history'" class="content-area history-content-area" data-layout-anchor="history-content">
            <HistoryView
              :submitting="submitting"
              @remodel="handleRemodel"
              @open-project="handleOpenProject"
              @view-paper="handleViewPaper"
              @new-task="switchView('new')"
            />
          </section>

          <section v-else-if="currentView === 'paper'" class="content-area" data-layout-anchor="paper-content">
            <PaperView
              :task-id="selectedTaskId"
              @back="switchView('history')"
            />
          </section>

          <section v-else-if="currentView === 'running'" class="content-area" :aria-label="statusText" data-layout-anchor="running-content">
            <ModelSheet v-if="guidedTask && pendingInputs?.ready" :key="currentTaskId" :task-id="currentTaskId"
              :pending-error="pendingError" :budget="modelBudget" @start="runConfirmed" @refresh="refreshGuided"
              @dirty="sheetChanged = $event" @back="handleRunningBack" @budget="updateBudget" />
            <section v-else-if="pendingInputs" class="pending-submission" aria-labelledby="pending-heading">
              <small>任务 {{ currentTaskId }}</small>
              <h2 id="pending-heading">已保存，尚未启动</h2>
              <p v-if="guidedTask">请补齐原件后核对模型。计算在本机完成，不需要模型密钥。</p>
              <template v-else>
              <p v-if="pendingInputs.offline_example">离线示例，使用本地求解和复核，不调用外部模型。</p>
              <template v-else-if="guidanceOrigin">
                <RevisionNotice :origin="guidanceOrigin" />
                <p>本次在线润色会将下列题面、文稿和要求发送给所列模型服务商，按服务商计费。仅可修改列出的标题和说明，不能更改条件或答案。</p>
              </template>
              <p v-else>请核对本次材料。启动后会将题面、文稿、相关数据、任务要求及工具上下文发送给配置的模型，按服务商计费。</p>
              <ModelBudgetPanel v-if="modelBudget" :budget="modelBudget" :status="taskStatus" :task-id="currentTaskId" />
              <p v-else-if="!pendingInputs.offline_example" role="alert">未获取任务费用上限，请刷新状态。</p>
              <p v-if="pendingInputs.destinations?.length"><strong>模型服务地址</strong>　{{ pendingInputs.destinations.join('、') }}</p>
              <p v-if="pendingInputs.model_config_changed" role="alert">模型、服务地址或预算配置已变化，请核对设置后重新提交。</p>
              <p v-else-if="pendingInputs.missing_credentials?.length" role="alert">
                缺少密钥 {{ pendingInputs.missing_credentials.join('、') }}。请在设置页保存对应的 API Key，再从项目打开本任务或刷新状态。
              </p>
              </template>
              <p v-if="pendingInputs.primary"><strong>主原件</strong>　{{ pendingInputs.primary }}</p>
              <div v-if="pendingInputs.question">
                <strong>题面及补充要求</strong>
                <p class="pending-question" tabindex="0">{{ pendingInputs.question }}</p>
              </div>
              <div v-if="pendingInputs.paper_content">
                <strong>待润色正文</strong>
                <p class="pending-question" tabindex="0">{{ pendingInputs.paper_content }}</p>
              </div>
              <div v-if="pendingInputs.polishing_requirements">
                <strong>润色要求</strong>
                <p class="pending-question" tabindex="0">{{ pendingInputs.polishing_requirements }}</p>
              </div>
              <p v-if="pendingInputs.files.length"><strong>已保存数据</strong>　{{ pendingInputs.files.join('、') }}</p>
              <p v-if="pendingInputs.input_error" role="alert">{{ pendingInputs.input_error }}</p>
              <p v-else-if="pendingInputs.missing_uploads.length" class="pending-missing">
                本次仍需上传 {{ pendingInputs.missing_uploads.map(item => item.filename).join('、') }}。同名旧文件不能代替本次上传。
              </p>
              <p v-else-if="pendingInputs.needs_source" class="pending-missing">
                请补传{{ currentTaskType === 'polish' ? '论文' : '题面' }}原件。
              </p>
              <label v-if="!pendingInputs.ready && !pendingInputs.input_error" class="pending-file">补传文件
                <input type="file" :disabled="submitting" @change="uploadPendingFile" />
              </label>
              <p v-if="pendingError" role="alert">{{ pendingError }}</p>
              <div class="pending-actions">
                <button type="button" :disabled="submitting" @click="handleRunningBack">返回</button>
                <button type="button" :disabled="submitting" @click="openExistingTask(currentTaskId)">刷新状态</button>
                <button v-if="!guidedTask" type="button" :disabled="submitting || !pendingInputs.ready || !budgetReady" @click="launchPending">启动原任务</button>
              </div>
            </section>
            <ChatView
              v-else
              :task-id="currentTaskId"
              :messages="messages"
              :progress="progress"
              :stage="currentStage"
              :result="taskResult"
              :status="taskStatus"
              :sync-note="isRunning ? syncNote : ''"
              :delivery-invalid="deliveryInvalid || replayInvalid"
              :guided="guidedTask"
              :key="currentTaskId"
              :task-type="currentTaskType"
              :is-revision="isRevision"
              :guidance-origin="guidanceOrigin"
              :stopping="isStoppingTask"
              @back="handleRunningBack"
              @new-task="handleStartFreshTask"
              @view-paper="handleViewPaperFromResult"
              @stop="handleStopTask"
            >
              <template #model-budget>
                <ModelBudgetPanel v-if="modelBudget && (!guidedTask || modelBudget.calls_total > 0)" :budget="modelBudget" :status="taskStatus"
                  :task-id="currentTaskId" @reconciled="updateBudget" />
              </template>
              <template #guidance-actions>
                <button v-if="replayInvalid" type="button" @click="openExistingTask(currentTaskId)">重新读取</button>
                <TaskDelivery v-else :task-id="currentTaskId" :status="taskStatus" :loading="submitting || !!modelBudget?.unsettled"
                  @invalidated="deliveryInvalid = $event" @remodel="handleRemodel"
                  @open="openExistingTask" @budget="updateBudget" />
              </template>
            </ChatView>
          </section>

          <section v-else class="content-area">
            <SettingsPage @new-task="switchView('new')" />
          </section>
        </section>
      </Transition>
    </main>
  </div>
</template>

<script setup lang="ts">
import { computed, defineAsyncComponent, onBeforeUnmount, onMounted, ref } from 'vue'
import ModelSheet from './components/ModelSheet.vue'
import TaskInput from './components/TaskInput.vue'
import TaskDelivery from './components/TaskDelivery.vue'
import ModelBudgetPanel, { type ModelBudget } from './components/ModelBudgetPanel.vue'
import ChatView from './components/ChatView.vue'
import HistoryView from './components/HistoryView.vue'
import RevisionNotice from './components/RevisionNotice.vue'
import SettingsPage from './components/SettingsPage.vue'
import type { WorkflowMode } from './constants/workflowModes'
import type { Draft, FormulaDraft, ScienceDraft, SheetState } from './modelSheet'
import type {
  SubproblemCapabilityPayload,
  VerificationLayerPayload,
} from './verificationLayers'

const PaperView = defineAsyncComponent(() => import('./components/PaperView.vue'))

type TaskType = 'guidance' | 'writing' | 'polish'

interface RuntimeMessage {
  type: string
  agent?: string
  content?: string
  section?: string
  message?: string
  data?: {
    task_id: string
    status: string
    stage: string
    progress: number
    message: string
    task_type?: TaskType
    current_subtask?: string
    primary_artifact_type?: string
    markdown_path?: string
    guidance_path?: string
    paper_path?: string
    docx_path?: string
    notebook_path?: string
    work_dir?: string
    error_message?: string
    error_code?: string
    audit_status?: string
    audit_summary?: string
    audit_blocks?: unknown
    verification_layers?: VerificationLayerPayload
    capability_coverage?: SubproblemCapabilityPayload[]
  }
}

interface HistoryTask {
  task_id: string
  question: string
  status: string
  task_type: TaskType
  workflow_mode?: WorkflowMode
  created_at: string
  has_paper: boolean
  has_guidance?: boolean
  has_notebook: boolean
  revision_count: number
  is_revision: boolean
  parent_task_id: string
}

interface PendingInputs {
  ready: boolean
  input_error?: string
  question: string
  paper_content?: string
  polishing_requirements?: string
  destinations?: string[]
  missing_credentials?: string[]
  model_config_changed?: boolean
  primary: string
  files: string[]
  needs_source: boolean
  offline_example: string
  missing_uploads: { filename: string, purpose: string }[]
}

interface TaskDetail {
  modeling_mode?: 'guided' | 'automatic'
  task_id: string
  guidance_origin?: { task_id: string; status: string }
  status: string
  task_type: TaskType
  workflow_mode?: WorkflowMode
  work_dir: string
  auto_started?: boolean
  pending_inputs?: PendingInputs
  model_budget?: ModelBudget | null
  error_code?: string
  error_message?: string
}

interface TaskContext {
  task_id: string
  primary_artifact_type?: string
  markdown_path?: string
  audit_status?: string
  audit_summary?: string
  audit_blocks?: unknown
  verification_layers?: VerificationLayerPayload
  capability_coverage?: SubproblemCapabilityPayload[]
}

interface TaskResultPayload {
  task_id: string
  status: string
  task_type: TaskType
  primary_artifact_type?: string
  markdown_path?: string
  guidance_path?: string
  paper_path: string
  docx_path?: string
  notebook_path: string
  work_dir: string
  error_message?: string
  error_code?: string
  audit_status?: string
  audit_summary?: string
  audit_blocks?: unknown
  verification_layers?: VerificationLayerPayload
  capability_coverage?: SubproblemCapabilityPayload[]
}

interface TaskDraftPayload {
  question: string
  files: File[]
  primarySource: string
}

// 视图状态
type ViewState = 'new' | 'history' | 'paper' | 'running' | 'settings'
const currentView = ref<ViewState>('new')

// 任务状态
const currentTaskId = ref('')
const isRunning = ref(false)
const syncNote = ref('')
const pendingInputs = ref<PendingInputs | null>(null)
const modelBudget = ref<ModelBudget | null>(null)
const budgetReady = computed(() => !!pendingInputs.value?.offline_example || (
  !!modelBudget.value?.rate_cny_per_million && !pendingInputs.value?.model_config_changed &&
  !pendingInputs.value?.missing_credentials?.length
))

// 较早的轮询回包不能覆盖已收到的用量或补记。
function updateBudget(taskId: string, next?: ModelBudget | null) {
  if (taskId !== currentTaskId.value || !next) return
  const old = modelBudget.value
  if (old && (old.calls_total > next.calls_total || old.reconciliation ||
      (old.calls_total === next.calls_total && !old.unsettled && next.unsettled))) return
  modelBudget.value = next
}
const pendingError = ref('')
const submitting = ref(false)
const deliveryInvalid = ref(false)
const isRevision = ref(false)
const guidanceOrigin = ref<TaskDetail['guidance_origin']>()
const messages = ref<RuntimeMessage[]>([])
const progress = ref(0)
const currentStage = ref('')
const taskStatus = ref('idle')
const statusText = computed(() => {
  const labels: Record<string, string> = {
    pending: '待确认', running: '运行中', partial: '部分子题已完成',
    blocked: '流程已阻断', completed: '流程已结束', failed: '任务失败', cancelled: '任务已停止',
  }
  return labels[taskStatus.value] || '项目'
})
const taskResult = ref<TaskResultPayload | null>(null)
const replayInvalid = computed(() => taskResult.value?.error_code === 'publication_invalid')
const selectedTaskId = ref('')
const runtimeSourceView = ref<'new' | 'history'>('new')
const isStoppingTask = ref(false)
const currentTaskType = ref<TaskType>('writing')

let activeSocket: WebSocket | null = null
let messagePoller: number | null = null

const terminalTaskStatuses = new Set([
  'blocked',
  'partial',
  'completed',
  'failed',
  'cancelled',
])

const publicCases = ref(false)
const publicExamples = [
  { id: 'pails', title: 'Milk Pails', description: 'USACO 第 4 组 · 求整桶倒入的最大奶量。' },
  { id: 'norris', title: 'NIST Norris', description: '用 36 对观测拟合直线，逐行复核残差。' },
  { id: 'cutting', title: '截断切割', description: '1997 国赛 B · 比较切序，求换向费临界值。' },
] as const
const examples = [
  { id: 'integer', title: '回放整数规划', description: '求解有界整数优化，检查最优解与约束余量。' },
  { id: 'regression', title: '回放一元回归', description: '读取工作簿的 11 对观测，拟合带截距的直线。' },
  { id: 'missing', title: '补件演练', description: '从缺少工作簿开始，补充数据并对照两版结果。' },
] as const
const guidedTask = ref(false)
const sheetChanged = ref(false)
const loadingExample = ref(false)
const busy = computed(() => submitting.value || isRunning.value || loadingExample.value)

async function tryExample(kind: Draft['kind']) {
  if (busy.value) return
  loadingExample.value = true
  try {
    const files: File[] = []
    let initial: FormulaDraft | ScienceDraft | undefined
    let question = '变量 x 和 y 均为非负整数。最大化 x + 10y。\n须同时满足 x + 7y ≤ 17.5 和 x ≤ 3.5。\n求一组最优解和对应目标值。'
    if (kind === 'numpy') {
      const csv = '时间,电压,电流\n0,2,1\n1,4,1\n3,3,2\n6,2,2\n'
      files.push(new File([csv], 'power.csv', { type: 'text/csv' }))
      question = '时间单位为秒，电压单位为伏，电流单位为安。逐行计算功率，用梯形法积分求电能与电荷量，并报告峰值功率与按时长加权的平均功率。'
      initial = { kind, filename: 'power.csv', sheet: '',
        bindings: [{ name: 't', column: '时间' }, { name: 'u', column: '电压' }, { name: 'i', column: '电流' }],
        code: ['power = u * i', 'energy_J = np.trapezoid(power, t)', 'charge_C = np.trapezoid(i, t)',
          'peak_W = np.max(power)', 'avg_W = energy_J / (np.max(t) - np.min(t))'].join('\n'),
        outputs: ['energy_J', 'charge_C', 'peak_W', 'avg_W'] }
    } else if (kind === 'formula') {
      const csv = 't,总量\n0,5.5\n1,7\n2,8.5\n3,10\n4,11.5\n5,11\n6,10.5\n7,10\n8,9.5\n9,9\n'
      files.push(new File([csv], 'series.csv', { type: 'text/csv' }))
      question = '将总量分成基线和趋势。基线为 2+0.5*t，延迟 1 个时间单位，趋势为 a+b*t+c*max(t-k,0)。按 b≥0、c≤0，在整数 1 至 8 中选择折点 k，求两个分量在自身时刻 2 和 7 的值，检查重构误差。'
      initial = { kind, filename: 'series.csv', sheet: '', x: 't', y: '总量',
        equations: '基线@1 = 2+0.5*t\n趋势 = a+b*t+c*max(t-k,0)', grid: '1:8', bounds: 'b>=0,c<=0', points: '2,7' }
    } else if (kind === 'route') {
      const edges = '起点,终点,时间,距离,容量\nA,B,2,4,10\nB,D,2,4,10\nA,C,4,1,10\nC,D,2,2,10\n'
      files.push(new File([edges], 'roads.csv', { type: 'text/csv' }))
      question = '在有向路网中，从 A 到 D 找出总时间最短的路径，时间单位为分钟。'
    } else if (kind === 'regression') {
      const response = await fetch('/api/examples/observations.xlsx')
      if (!response.ok) throw new Error('示例工作簿暂时无法读取。')
      files.push(new File([await response.blob()], 'observations.xlsx'))
      question = '附件 observations.xlsx 的工作表 observations 含有 11 对观测。x1 是自变量，y1 是响应变量。\n请用全部观测做带截距的一元线性回归，报告截距和斜率。'
    }
    if (currentView.value === 'new') {
      await handleSubmit({ question, files, primarySource: '' }, initial)
    }
  } catch (error) {
    window.alert(error instanceof Error ? error.message : '无法加载示例。')
  } finally {
    loadingExample.value = false
  }
}

function runConfirmed(taskId: string) {
  if (currentTaskId.value !== taskId || !guidedTask.value || !pendingInputs.value?.ready ||
      activeSocket || submitting.value) return
  sheetChanged.value = false
  startWebSocket(taskId, false, 'history', 'guidance')
}

function refreshGuided(taskId: string) {
  if (taskId === currentTaskId.value) void openExistingTask(taskId)
}

function switchView(view: ViewState) {
  if (sheetChanged.value && !window.confirm('草稿还有未保存的修改，确定离开吗？')) return
  if (currentView.value === 'running') {
    stopRuntimeTracking()
    resetRuntimeState()
  }
  currentView.value = view
}

function resetRuntimeState() {
  sheetChanged.value = false
  guidedTask.value = false
  pendingInputs.value = null
  pendingError.value = ''
  if (window.location.hash.startsWith('#task/')) {
    window.history.replaceState(null, '', window.location.pathname + window.location.search)
  }
  currentTaskId.value = ''
  messages.value = []
  progress.value = 0
  currentStage.value = ''
  taskResult.value = null
  taskStatus.value = 'idle'
  isRunning.value = false
  isRevision.value = false
  currentTaskType.value = 'guidance'
  isStoppingTask.value = false
}

function stopMessagePolling() {
  if (messagePoller !== null) {
    window.clearInterval(messagePoller)
    messagePoller = null
  }
}

function closeRuntimeSocket() {
  if (activeSocket) {
    activeSocket.close()
    activeSocket = null
  }
}

function stopRuntimeTracking() {
  stopMessagePolling()
  closeRuntimeSocket()
}

function prepareRuntimeView(
  taskId: string,
  isRev: boolean,
  source: 'new' | 'history',
  status: string = 'running',
  taskType: TaskType = 'writing'
) {
  stopRuntimeTracking()
  pendingInputs.value = null
  pendingError.value = ''
  runtimeSourceView.value = source
  if (taskId !== currentTaskId.value) {
    modelBudget.value = null
    sheetChanged.value = false
    guidedTask.value = false
    guidanceOrigin.value = undefined
  }
  currentTaskId.value = taskId
  deliveryInvalid.value = false
  syncNote.value = ''
  window.history.replaceState(null, '', '#task/' + encodeURIComponent(taskId))
  isRevision.value = isRev
  currentTaskType.value = taskType
  taskStatus.value = status
  isRunning.value = status === 'running' || status === 'pending'
  currentView.value = 'running'
  messages.value = []
  progress.value = terminalTaskStatuses.has(status) ? 1 : 0
  currentStage.value = terminalTaskStatuses.has(status) ? 'done' : ''
  taskResult.value = null
}

async function fetchTaskDetail(taskId: string): Promise<TaskDetail | null> {
  const res = await fetch(`/api/tasks/${taskId}`)
  if (!res.ok) return null
  const detail: TaskDetail = await res.json()
  if (detail.task_id !== taskId) return null
  updateBudget(taskId, detail.model_budget)
  return detail
}

function showPending(detail: TaskDetail) {
  if (detail.task_id !== currentTaskId.value || detail.status !== 'pending' ||
      detail.auto_started !== false || !detail.pending_inputs || activeSocket) return false
  stopMessagePolling()
  isRunning.value = false
  taskStatus.value = 'pending'
  guidedTask.value = detail.modeling_mode === 'guided'
  pendingInputs.value = detail.pending_inputs
  return true
}

function launchPending() {
  if (guidedTask.value || !pendingInputs.value?.ready || !budgetReady.value || activeSocket || submitting.value) return
  startWebSocket(currentTaskId.value, isRevision.value, 'history', currentTaskType.value)
}

async function uploadTaskFile(taskId: string, file: File, purpose: string) {
  const body = new FormData()
  body.append('file', file)
  body.append('purpose', purpose)
  const response = await fetch('/api/tasks/' + encodeURIComponent(taskId) + '/upload', { method: 'POST', body })
  if (!response.ok) {
    const data = await response.json().catch(() => ({}))
    throw new Error(data.detail || '上传文件失败，请重试。')
  }
}

async function uploadPendingFile(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  const pending = pendingInputs.value
  if (!pending || !file || submitting.value) return
  const taskId = currentTaskId.value
  const missing = pending.missing_uploads
  const expected = missing.find(item => item.filename === file.name)
  if (missing.length && !expected) {
    pendingError.value = '请选择 ' + missing.map(item => item.filename).join('、')
    return
  }
  const purpose = expected?.purpose || (currentTaskType.value === 'polish' ? 'paper_source' : 'question_source')
  submitting.value = true
  try {
    await uploadTaskFile(taskId, file, purpose)
    if (taskId === currentTaskId.value) await openExistingTask(taskId)
  } catch (error) {
    if (taskId === currentTaskId.value) pendingError.value = error instanceof Error ? error.message : '上传失败，请重试。'
  } finally {
    submitting.value = false
  }
}

function rejectTaskReplay(taskId: string) {
  if (currentTaskId.value !== taskId) return
  stopRuntimeTracking()
  isRunning.value = false
  progress.value = 1
  currentStage.value = 'done'
  messages.value = []
  taskStatus.value = 'blocked'
  taskResult.value = {
    task_id: taskId, task_type: currentTaskType.value, status: 'blocked',
    paper_path: '', notebook_path: '', work_dir: '',
    error_code: 'publication_invalid', error_message: '报告或发布证据已变化，请重新核验。',
  }
}

async function fetchTaskContext(taskId: string): Promise<TaskContext | null> {
  const res = await fetch(`/api/history/${taskId}`)
  if (res.status === 409) rejectTaskReplay(taskId)
  if (!res.ok) return null
  return res.json()
}

function hydrateRuntimeState(runtimeMessages: RuntimeMessage[]) {
  const progressMessages = runtimeMessages.filter(
    (msg) => msg.type === 'progress' && msg.data
  )
  const lastProgress = progressMessages[progressMessages.length - 1]
  if (lastProgress?.data) {
    progress.value = lastProgress.data.progress ?? progress.value
    currentStage.value = lastProgress.data.stage || currentStage.value
  }

  const terminalMessage = [...runtimeMessages].reverse().find(
    (msg) => msg.type === 'result' || msg.type === 'error' || msg.type === 'cancelled'
  )
  if (terminalMessage?.data) {
    isRunning.value = false
    stopMessagePolling()
    if (terminalMessage.data.task_type) {
      currentTaskType.value = terminalMessage.data.task_type
    }
    if (terminalMessage.type === 'result') {
      taskResult.value = terminalMessage.data as TaskResultPayload
      taskStatus.value = String(terminalMessage.data.status || 'completed')
      progress.value = 1
      currentStage.value = 'done'
    } else if (terminalMessage.type === 'error') {
      taskResult.value = terminalMessage.data as TaskResultPayload
      taskStatus.value = 'failed'
    } else {
      taskResult.value = null
      taskStatus.value = 'cancelled'
      progress.value = 1
      currentStage.value = 'done'
      isRunning.value = false
    }
  }
}

async function syncTaskMessages(taskId: string) {
  try {
    const res = await fetch(`/api/tasks/${taskId}/messages`)
    if (currentTaskId.value !== taskId || replayInvalid.value) return
    if (!res.ok) {
      if (res.status === 409) {
        rejectTaskReplay(taskId)
      } else if (res.status === 404) {
        stopRuntimeTracking()
        taskStatus.value = 'failed'
        isRunning.value = false
      }
      return
    }
    const data = await res.json()
    if (currentTaskId.value !== taskId || replayInvalid.value) return
    updateBudget(taskId, data.model_budget)
    // 服务端先追加日志再推送。同一任务的旧快照不能覆盖已收到的后续事件。
    if (Array.isArray(data.messages) && data.messages.length > messages.value.length) {
      messages.value = data.messages
    }
    if (!taskResult.value && taskStatus.value !== 'cancelled') hydrateRuntimeState(messages.value)
    // Only creation opens a WebSocket. Reopening it after a disconnect can start a second workflow.
    if (!activeSocket && isRunning.value) {
      const detail = await fetchTaskDetail(taskId)
      if (detail && showPending(detail)) return
      if (detail && terminalTaskStatuses.has(detail.status) && currentTaskId.value === taskId) {
        await restoreTerminalResult(detail)
      }
    }
  } catch (error) {
    if (currentTaskId.value === taskId && isRunning.value) {
      syncNote.value = '连接暂时中断，正在重试同步原任务进度。请勿重复提交。'
    }
    console.warn('暂时无法同步任务进度', error)
  }
}

function startMessagePolling(taskId: string) {
  stopMessagePolling()
  void syncTaskMessages(taskId)
  messagePoller = window.setInterval(() => {
    if (currentTaskId.value === taskId) {
      void syncTaskMessages(taskId)
    }
  }, 1200)
}

async function restoreTerminalResult(detail: TaskDetail, task?: HistoryTask) {
  const context = await fetchTaskContext(detail.task_id)
  if (currentTaskId.value !== detail.task_id || taskResult.value) return
  stopMessagePolling()
  isRunning.value = false
  taskStatus.value = detail.status
  currentStage.value = 'done'
  progress.value = 1
  const primaryArtifactType = context?.primary_artifact_type || (detail.task_type === 'polish' ? 'paper' : 'guidance')
  const markdownPath = context?.markdown_path || (task?.has_paper ? `${detail.work_dir}\\${primaryArtifactType === 'guidance' ? 'guidance.md' : 'res.md'}` : '')
  taskResult.value = {
    task_id: detail.task_id,
    status: detail.status,
    task_type: detail.task_type,
    primary_artifact_type: primaryArtifactType,
    markdown_path: markdownPath,
    guidance_path: primaryArtifactType === 'guidance' ? markdownPath : '',
    paper_path: markdownPath,
    docx_path: '',
    notebook_path: task?.has_notebook ? 'notebook.ipynb' : '',
    work_dir: detail.work_dir,
    error_code: detail.error_code,
    error_message: detail.status === 'failed' ? detail.error_message || '任务执行失败，请查看过程日志。' : '',
    audit_status: context?.audit_status || '',
    audit_summary: context?.audit_summary || '',
    audit_blocks: context?.audit_blocks,
    verification_layers: context?.verification_layers,
    capability_coverage: context?.capability_coverage,
  }
}

// ============================================================
// 普通任务提交 (题目 + 数据集文件)
// ============================================================
async function submitTask(
  endpoint: string,
  body: Record<string, unknown>,
  taskType: TaskType,
  uploads: { file: File; purpose: string }[] = [],
  initial?: FormulaDraft | ScienceDraft,
) {
  if (submitting.value || isRunning.value) return
  submitting.value = true
  let taskId = ''
  try {
    if (uploads.length) {
      body = { ...body, expected_uploads: uploads.map(({ file, purpose }) => ({ filename: file.name, purpose })) }
    }
    const createRes = await fetch(endpoint, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    })
    if (!createRes.ok) {
      const data = await createRes.json().catch(() => ({}))
      throw new Error(data.detail?.message || data.detail || '创建任务失败')
    }
    const task = await createRes.json()
    taskId = task.task_id
    if (!taskId) throw new Error('未收到任务编号，请检查项目列表。')
    for (const { file, purpose } of uploads) {
      await uploadTaskFile(taskId, file, purpose)
    }
    if (initial) {
      const url = '/api/tasks/' + encodeURIComponent(taskId) + '/model-sheet'
      const response = await fetch(url)
      if (!response.ok) throw new Error('无法读取示例原表，请重新核对。')
      const { version, source_digest }: SheetState = await response.json()
      const saved = await fetch(url, {
        method: 'PUT', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ version, source_digest, draft: initial }),
      })
      if (!saved.ok) throw new Error('未保存示例步骤，请在计算条件中重新填写。')
    }
    if (task.offline_example) {
      startWebSocket(taskId, false, currentView.value === 'new' ? 'new' : 'history', taskType)
    } else {
      await openExistingTask(taskId)
    }
  } catch (e) {
    const reason = e instanceof Error ? e.message : '创建任务失败'
    if (!taskId) window.alert(reason)
    else {
      await openExistingTask(taskId)
      if (currentTaskId.value === taskId && pendingInputs.value) pendingError.value = reason
    }
  } finally {
    submitting.value = false
  }
}

function runExample(example: typeof examples[number]['id'] | typeof publicExamples[number]['id']) {
  return submitTask('/api/tasks', { task_type: 'guidance', question: '', offline_example: example }, 'guidance')
}

function handleSubmit(payload: TaskDraftPayload, initial?: FormulaDraft | ScienceDraft) {
  return submitTask('/api/tasks', {
    question: payload.question, task_type: 'guidance', modeling_mode: 'guided',
    review_requests: 4, expect_files: payload.files.length > 0,
  }, 'guidance', payload.files.map(file => ({
    file, purpose: file.name === payload.primarySource ? 'question_source' : 'supplementary_data',
  })), initial)
}

function handleRemodel(taskId: string, question: string, file?: File) {
  return submitTask(`/api/tasks/${encodeURIComponent(taskId)}/remodel`,
    question.trim() ? { question } : {}, 'guidance', file ? [{ file, purpose: 'data' }] : [])
}

function handleViewPaper(taskId: string) {
  selectedTaskId.value = taskId
  currentView.value = 'paper'
}

async function handleOpenProject(task: HistoryTask) {
  await openExistingTask(task.task_id, task)
}

async function openExistingTask(taskId: string, task?: HistoryTask) {
  prepareRuntimeView(taskId, !!task?.is_revision, 'history', 'pending', task?.task_type)
  try {
    const detail = await fetchTaskDetail(taskId)
    if (currentTaskId.value !== taskId) return
    if (!detail) throw new Error('找不到该任务。')
    currentTaskType.value = detail.task_type
    guidedTask.value = detail.modeling_mode === 'guided'
    guidanceOrigin.value = detail.guidance_origin
    taskStatus.value = detail.status
    if (showPending(detail)) return
    isRunning.value = !terminalTaskStatuses.has(detail.status)
    if (isRunning.value) {
      syncNote.value = '正在同步原任务进度。'
      startMessagePolling(taskId)
      return
    }
    progress.value = 1
    currentStage.value = 'done'
    await syncTaskMessages(taskId)
    if (currentTaskId.value === taskId && !taskResult.value && detail.status !== 'cancelled') {
      await restoreTerminalResult(detail, task)
    }
  } catch (error) {
    if (currentTaskId.value !== taskId) return
    switchView('history')
    window.alert(error instanceof Error ? error.message : '无法打开任务。')
  }
}

function openLinkedTask() {
  const taskId = window.location.hash.match(/^#task\/([\w-]+)$/)?.[1]
  if (taskId && currentTaskId.value !== taskId) void openExistingTask(taskId)
}

onMounted(() => {
  openLinkedTask()
  window.addEventListener('hashchange', openLinkedTask)
})

// ============================================================
// WebSocket 连接
// ============================================================
function startWebSocket(
  taskId: string,
  isRev: boolean,
  source: 'new' | 'history',
  taskType: TaskType = currentTaskType.value
) {
  prepareRuntimeView(taskId, isRev, source, 'running', taskType)
  startMessagePolling(taskId)

  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  const wsUrl = `${protocol}//${window.location.host}/ws/${taskId}`
  const ws = new WebSocket(wsUrl)
  activeSocket = ws
  let received = 0

  ws.onmessage = (event) => {
    if (activeSocket !== ws || taskId !== currentTaskId.value) return
    syncNote.value = ''
    const msg: RuntimeMessage = JSON.parse(event.data)

    // 新任务的连接与日志从同一个事件开始。按位置合并，保留重复发生的复审。
    received += 1
    if (received > messages.value.length) messages.value.push(msg)
    else if (msg.type === 'progress') return

    if (msg.type === 'progress' && msg.data) {
      progress.value = msg.data.progress
      currentStage.value = msg.data.stage
      if (msg.data.task_type) {
        currentTaskType.value = msg.data.task_type
      }
    } else if (msg.type === 'result') {
      taskResult.value = msg.data as TaskResultPayload
      currentTaskType.value = (msg.data?.task_type as TaskType) || currentTaskType.value
      taskStatus.value = String(msg.data?.status || 'completed')
      progress.value = 1
      currentStage.value = 'done'
      isRunning.value = false
      void syncTaskMessages(taskId)
      ws.close()
    } else if (msg.type === 'error') {
      if (msg.data?.error_code === 'START_FAILED') {
        const reason = msg.data.error_message || msg.message || '启动失败，请核对任务状态。'
        void openExistingTask(taskId).then(() => {
          if (currentTaskId.value === taskId && pendingInputs.value) pendingError.value = reason
        })
        return
      }
      if (msg.data?.error_code === 'publication_invalid') {
        rejectTaskReplay(taskId)
        return
      }
      taskResult.value = msg.data as TaskResultPayload
      currentTaskType.value = (msg.data?.task_type as TaskType) || currentTaskType.value
      taskStatus.value = 'failed'
      isRunning.value = false
      void syncTaskMessages(taskId)
      ws.close()
    } else if (msg.type === 'cancelled') {
      taskResult.value = null
      taskStatus.value = 'cancelled'
      progress.value = 1
      currentStage.value = 'done'
      isRunning.value = false
      void syncTaskMessages(taskId)
      ws.close()
    } else {
      void syncTaskMessages(taskId)
    }
  }

  ws.onclose = () => {
    if (activeSocket !== ws) return
    activeSocket = null
    if (isRunning.value) {
      syncNote.value = '实时连接已断开，正在同步原任务进度。请勿重复提交。'
      void syncTaskMessages(taskId)
    } else stopMessagePolling()
  }
}

function handleRunningBack() {
  switchView(runtimeSourceView.value)
}

function handleStartFreshTask() {
  stopRuntimeTracking()
  resetRuntimeState()
  currentView.value = 'new'
}

async function handleStopTask(taskId: string) {
  if (!taskId || isStoppingTask.value) return

  const confirmed = window.confirm('停止后当前运行中的任务会被中断，是否继续？')
  if (!confirmed) return

  isStoppingTask.value = true
  try {
    const res = await fetch(`/api/tasks/${taskId}`, { method: 'DELETE' })
    if (taskId !== currentTaskId.value) return
    if (!res.ok) {
      const data = await res.json().catch(() => ({}))
      const detail = data.detail || '停止任务失败'
      if (res.status === 400 && String(detail).includes('任务当前不在运行中')) {
        if (currentTaskId.value === taskId) await openExistingTask(taskId)
        return
      }
      throw new Error(detail)
    }

    taskStatus.value = 'cancelled'
    isRunning.value = false
    progress.value = 1
    currentStage.value = 'done'
    messages.value = [
      ...messages.value,
      {
        type: 'cancelled',
        agent: 'system',
        message: '任务已停止',
        data: {
          task_id: taskId,
          status: 'cancelled',
          stage: 'done',
          progress: 1,
          message: '任务已停止',
        },
      },
    ]
    stopRuntimeTracking()
  } catch (error) {
    console.error('停止任务失败:', error)
    window.alert(error instanceof Error ? error.message : '停止任务失败，请重试')
  } finally {
    isStoppingTask.value = false
  }
}

function handleViewPaperFromResult(taskId: string) {
  handleViewPaper(taskId || currentTaskId.value)
}

onBeforeUnmount(() => {
  currentTaskId.value = ''
  window.removeEventListener('hashchange', openLinkedTask)
  stopRuntimeTracking()
})
</script>

<style scoped>
.page { min-height: 100vh; }
.header { background: #fff; border-bottom: 1px solid var(--line); }
.header-inner, .brand, .nav { display: flex; align-items: center; }
.header-inner { width: min(1080px, 92%); margin: 0 auto; height: 68px; justify-content: space-between; }
button { background: none; border: none; cursor: pointer; color: inherit; }
button:disabled { opacity: .55; cursor: not-allowed; }
.brand { font-size: 21px; font-weight: 720; letter-spacing: -.7px; gap: 9px; }
.brand svg { color: var(--blue); }
.nav { gap: 14px; height: 100%; }
.nav button { position: relative; height: 100%; padding: 0 10px; font-size: 15px; font-weight: 550; color: #566175; }
.nav button[aria-current], .nav button:hover { color: var(--blue); }
.nav button[aria-current]::after {
  content: ""; height: 3px; background: var(--blue); position: absolute; inset: auto 10px -1px; border-radius: 3px;
}
.view-fade-enter-active { transition: opacity .14s ease; }
.view-fade-enter-from { opacity: 0; }
.new-task { width: min(818px, 91%); margin: clamp(44px, 10vh, 120px) auto 70px; }
h1 { font-size: clamp(26px, 3vw, 35px); line-height: 1.3; font-weight: 680; letter-spacing: -.03em; }
.intro { color: #535f73; font-size: 15px; line-height: 1.7; margin: 11px 0 24px; }
.examples { margin-top: 32px; }
.examples h2 { font-size: 15px; font-weight: 600; margin-bottom: 12px; }
.quick-examples { display: grid; gap: 10px; grid-template-columns: repeat(2, minmax(0, 1fr)); }
.quick-examples .science-example { grid-column: 1 / -1; }
.quick-examples button {
  display: flex; text-align: left; gap: 14px; align-items: center;
  background: white; border: 1px solid var(--line); padding: 17px 14px; border-radius: 12px;
}
.quick-examples button:hover:not(:disabled) { border-color: #97b4df; box-shadow: var(--shadow-sm); }
.quick-examples svg { flex: none; width: 27px; stroke: var(--blue); stroke-width: 1.6; stroke-linecap: round; stroke-linejoin: round; }
.quick-examples strong { font-size: 15px; line-height: 1.6; font-weight: 600; }
.quick-examples small { display: block; font-size: 13px; margin-top: 2px; color: var(--muted); line-height: 1.55; }
.arrow { margin-left: auto; color: var(--blue); font-size: 19px; }
.other-tools, .back-entry { margin-top: 24px; color: var(--muted); font-size: 14px; }
.other-tools summary { cursor: pointer; width: fit-content; padding: 6px 0; }
.other-tools[open] summary { color: var(--text); font-weight: 600; }
.other-tools a, .other-tools button, .other-tools summary:hover { color: var(--blue); }
.replay-heading { display: flex; align-items: center; gap: 16px; flex-wrap: wrap; padding: 14px 0; }
.replays small, .other-tools p { font-size: 13px; line-height: 1.6; }
.replay-heading button[aria-pressed=false] { color: var(--muted); }
.replay-heading button[aria-pressed=true] { font-weight: 600; }
.replays { display: grid; gap: 10px; margin: 14px 0; }
.replays button { display: flex; flex-wrap: wrap; text-align: left; gap: 4px 16px; }
.replays strong { min-width: 7.5em; font-weight: 550; }
.replays small { color: var(--muted); }
.content-area { width: min(1080px, 93%); margin: 0 auto; padding: 28px 0 60px; }
.view-running .content-area { width: min(900px, 93%); }
.pending-submission {
  width: min(100%, 700px);
  margin: 4vh auto 0;
  padding: clamp(20px, 4vw, 36px);
  display: grid;
  gap: 16px;
  color: var(--text);
  background: #fff;
  border: 1px solid var(--line);
  border-radius: 12px;
  box-shadow: 0 18px 50px rgba(18, 31, 58, .06);
  overflow-wrap: anywhere;
  line-height: 1.65;
}
.pending-submission small { color: var(--blue); font-weight: 600; }
.pending-submission h2 { line-height: 1.25; }
.pending-question {
  background: #f4f7fc;
  padding: 14px;
  border-radius: 8px;
  white-space: pre-wrap;
  max-height: 28vh;
  overflow: auto;
}
.pending-submission .pending-missing { color: #80500d; }
.pending-submission [role="alert"] { color: #ad241d; }
.pending-file { display: grid; gap: 8px; min-width: 0; }
.pending-file input { width: 100%; min-width: 0; }
.pending-actions { display: flex; flex-wrap: wrap; gap: 10px; margin-top: 4px; }
.pending-actions button {
  cursor: pointer;
  color: var(--blue);
  background: white;
  padding: 10px 16px;
  border: 1px solid var(--line);
  border-radius: 8px;
  font-weight: 600;
}
.pending-actions button:last-child { margin-left: auto; border-color: var(--blue); background: var(--blue); color: white; }
.pending-actions button:disabled { cursor: not-allowed; opacity: .5; }

@media (max-width: 640px) {
  .header-inner { height: 58px; }
  .brand { font-size: 18px; gap: 5px; }
  .brand svg { width: 26px; }
  .nav { gap: 0; }
  .nav button { padding: 0 9px; font-size: 14px; }
  .quick-examples { grid-template-columns: minmax(0, 1fr); gap: 9px; }
  .quick-examples button { padding: 12px 16px; }
  .new-task { margin-top: 36px; }
  .intro { font-size: 14px; margin: 9px 0 18px; }
  .examples { margin-top: 24px; }
  .other-tools { margin-top: 16px; }
  .content-area { padding-top: 16px; }
  .pending-submission { margin-top: 0; padding: 16px; }
  .pending-actions button { padding: 10px; font-size: 14px; }
}
</style>
