<template>
  <div class="chat-container">
    <div v-if="!result && !interrupted" class="progress-section" role="status">
      <div class="progress-bar">
        <div class="progress-fill" :style="{ width: `${progress * 100}%` }"></div>
      </div>
      <div class="progress-info">
        <span class="progress-stage">{{ stageLabel }}</span>
        <span class="progress-percent">{{ Math.round(progress * 100) }}%</span>
      </div>
      <p v-if="syncNote" class="result-note" role="status">{{ syncNote }}</p>
      <slot name="model-budget" />
    </div>

    <div v-if="result || interrupted" class="result-card" :class="{ blocked: needsAttention }" role="status">
      <h3>{{ resultTitle }}</h3>
      <p v-if="result?.error_message" class="result-error">{{ result.error_message }}</p>
      <p v-else-if="interrupted" class="result-note">
        {{ taskStatus === 'cancelled' ? '已停止本次运行。' : '请查看过程日志，确认原因后再提交。' }}
      </p>
      <slot name="model-budget" />
      <RevisionNotice v-if="guidanceOrigin && !deliveryInvalid" :origin="guidanceOrigin" />
      <slot v-if="taskType === 'guidance'" name="guidance-actions" />
      <div v-if="result && !interrupted && !deliveryInvalid" class="result-files">
        <a
          v-if="primaryMarkdownPath"
          :href="guidanceDownloadUrl"
          :download="guidanceOrigin ? taskId + '-wording.md' : (isGuidanceResult ? 'guidance.md' : 'paper.md')"
          class="file-link"
        >
          {{ guided ? '下载技术明细 MD' : '下载 MD 报告' }}
        </a>
        <a v-if="showDocxLink" :href="getFileUrl(result.docx_path)" target="_blank" class="file-link">
          下载 DOCX
        </a>
        <a v-if="result.notebook_path" :href="getFileUrl(result.notebook_path)" target="_blank" class="file-link">
          查看 Notebook
        </a>
        <button v-if="guidanceOrigin" class="file-link" type="button" @click="$emit('viewPaper', taskId)">查看修订稿</button>
        <WorkspaceDownload v-if="guidanceOrigin" :filename="guidanceOrigin.task_id + '-workspace.zip'"
          :href="`/api/tasks/${encodeURIComponent(guidanceOrigin.task_id)}/workspace.zip`">下载原任务复算包</WorkspaceDownload>
        <WorkspaceDownload v-else-if="isGuidanceResult && result.work_dir" :filename="taskId + '-workspace.zip'"
          :href="`/api/tasks/${encodeURIComponent(taskId)}/workspace.zip`">下载工作区 ZIP</WorkspaceDownload>
      </div>

      <details v-if="isGuidanceResult && !deliveryInvalid && (auditStatus || capabilityCoverage.length || result?.verification_layers)"
        :open="needsAttention || taskStatus === 'partial'">
        <summary>验证与审核详情</summary>
        <p v-if="isGuidanceResult && auditStatus && !deliveryInvalid" class="result-audit">
          <strong>{{ auditLabel }}</strong>
          <span v-if="taskStatus === 'blocked' && auditStatus === 'PASS'">
            本次没有可发布的数学答案。
          </span>
          <span v-for="(item, i) in auditIssues" :key="i">{{ item }}</span>
        </p>
        <div v-if="isGuidanceResult && !deliveryInvalid && (!interrupted || result?.verification_layers)" class="verification-layers">
          <div
            v-for="layer in verificationLayers"
            :key="layer.key"
            class="verification-layer"
            :class="layer.tone"
          >
            <span class="verification-layer-label">{{ layer.label }}</span>
            <strong>{{ layer.statusLabel }}</strong>
          </div>
        </div>
        <section v-if="capabilityCoverage.length && !deliveryInvalid" class="capability-coverage">
          <h4>逐子问题能力覆盖</h4>
          <article
            v-for="item in capabilityCoverage"
            :key="item.subproblemId"
            class="capability-item"
            :class="item.tone"
          >
            <div class="capability-heading">
              <strong>{{ item.subproblemId }}</strong>
              <span>{{ item.statusLabel }}</span>
            </div>
            <p v-if="item.modelFamilies.length">模型族：{{ item.modelFamilies.join(' / ') }}</p>
            <p v-if="item.missingOperators.length" class="capability-missing">
              缺失算子：{{ item.missingOperators.join(', ') }}
            </p>
            <ul v-if="item.blockingReasons.length">
              <li v-for="reason in item.blockingReasons" :key="reason">原因：{{ reason }}</li>
            </ul>
            <ul v-if="item.recoveryActions.length" class="capability-recovery">
              <li v-for="action in item.recoveryActions" :key="action">恢复：{{ action }}</li>
            </ul>
          </article>
        </section>
      </details>
    </div>

    <details class="trace" :open="!result && !interrupted">
      <summary>{{ taskType === 'polish' ? '润色过程' : taskType === 'writing' ? '历史记录' : '计算过程' }}
        <span v-if="taskStatus === 'completed'"> · {{ stageLabel }}</span>
      </summary>
      <div class="agent-overview" role="group" aria-label="按阶段筛选">
        <button v-for="card in agentCards" :key="card.id" class="agent-card"
          :aria-pressed="selectedAgent === card.id" @click="selectedAgent = card.id">
          {{ card.label }} <span class="agent-card-count">{{ card.count }} 条</span>
        </button>
      </div>
      <div class="timeline-list" tabindex="0">
        <article v-for="item in filteredAgentMessages" :key="item.id" class="timeline-item">
          <div class="timeline-head">
            {{ item.agentLabel }}
            <span v-if="item.section && item.section !== item.text">{{ item.section }}</span>
            <span v-if="item.progress !== null">{{ item.progress }}%</span>
          </div>
          <pre v-if="item.isCode" class="timeline-code">{{ item.text }}</pre>
          <p v-else class="timeline-text">{{ item.text }}</p>
        </article>
        <p v-if="!filteredAgentMessages.length">{{ result || interrupted ? '没有记录到阶段消息。' : '正在等待进度消息…' }}</p>
      </div>
    </details>

    <div class="actions-bar">
      <button class="action-btn secondary" @click="$emit('back')">← 返回</button>
      <button v-if="isRunning" class="action-btn danger" :disabled="stopping" @click="$emit('stop', props.taskId)">
        {{ stopping ? '停止中...' : '停止任务' }}
      </button>
      <button v-if="result || interrupted" class="action-btn primary" @click="$emit('newTask')">新建任务</button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import WorkspaceDownload from './WorkspaceDownload.vue'
import RevisionNotice from './RevisionNotice.vue'
import {
  guidanceResultTitle,
  normalizeCapabilityCoverage,
  normalizeVerificationLayers,
} from '../verificationLayers'

type TaskType = 'guidance' | 'writing' | 'polish'

interface RuntimeMessage {
  type?: string
  agent?: string
  content?: string
  message?: string
  section?: string
  data?: {
    status?: string
    message?: string
    stage?: string
    progress?: number
    current_subtask?: string
    primary_artifact_type?: string
    markdown_path?: string
    guidance_path?: string
    paper_path?: string
    docx_path?: string
    notebook_path?: string
    work_dir?: string
    error_message?: string
    audit_status?: string
    audit_summary?: string
    audit_blocks?: unknown
  }
}

interface NormalizedMessage {
  id: string
  agent: string
  agentLabel: string
  kind: string
  text: string
  section: string
  progress: number | null
  isCode: boolean
}

interface AgentMeta {
  id: string
  label: string
}

const props = defineProps<{
  taskId: string
  messages: RuntimeMessage[]
  progress: number
  stage: string
  result: Record<string, any> | null
  status?: string
  deliveryInvalid?: boolean
  guided?: boolean
  syncNote?: string
  taskType: TaskType
  isRevision?: boolean
  guidanceOrigin?: { task_id: string; status: string }
  stopping?: boolean
}>()

defineEmits<{
  back: []
  newTask: []
  viewPaper: [taskId: string]
  stop: [taskId: string]
}>()

const selectedAgent = ref('all')

const guidanceAgentMeta: AgentMeta[] = [
    { id: 'breakdown', label: '题目拆解' },
    { id: 'source', label: '来源核对' },
    { id: 'modeling', label: '假设与建模' },
    { id: 'review', label: '模型审查' },
    { id: 'solve', label: '算法求解' },
    { id: 'analysis', label: '结果验证' },
    { id: 'charts', label: '图表一致性' },
    { id: 'writing', label: '方案组织' },
    { id: 'final_audit', label: '最终审查' },
]

const agentMetaByTaskType: Record<TaskType, AgentMeta[]> = {
  guidance: guidanceAgentMeta,
  writing: guidanceAgentMeta,
  polish: [
    { id: 'breakdown', label: '题目拆解' },
    { id: 'consistency', label: '模型一致性' },
    { id: 'recalculation', label: '数据复核' },
    { id: 'chart_consistency', label: '图文一致性' },
    { id: 'wording', label: '措辞修订' },
  ],
}

const agentTabs = computed(() => [
  { id: 'all', label: '总览' },
  ...agentMetaByTaskType[props.taskType],
])

const agentMetaMap = computed(() => Object.fromEntries(agentTabs.value.map((tab) => [tab.id, tab])))

const taskStatus = computed(() => props.result?.status || props.status || (props.result?.error_message ? 'failed' : ''))
const interrupted = computed(() => taskStatus.value === 'failed' || taskStatus.value === 'cancelled')
const isRunning = computed(() => !interrupted.value && !props.result && props.progress < 1)
const primaryMarkdownPath = computed(() => props.result?.markdown_path || props.result?.guidance_path || props.result?.paper_path || '')
const isGuidanceResult = computed(() => props.taskType === 'guidance' || props.result?.primary_artifact_type === 'guidance')
const guidanceDownloadUrl = computed(() => {
  if (isGuidanceResult.value && props.taskId) {
    return `/api/tasks/${encodeURIComponent(props.taskId)}/guidance.md`
  }
  return getFileUrl(primaryMarkdownPath.value)
})
const auditStatus = computed(() => String(props.result?.audit_status || '').toUpperCase())
const auditLabels: Record<string, string> = {
  PASS: '报告审计通过', PARTIAL: '报告审计部分通过', BLOCK: '报告审计未通过',
}
const auditLabel = computed(() => auditLabels[auditStatus.value] || '报告审计状态待确认')
const auditIssues = computed(() => {
  const blocks = props.result?.audit_blocks
  if (!Array.isArray(blocks)) return []
  return blocks.map(block => [block?.location, block?.type, block?.fix].filter(Boolean).join(' · ')).filter(Boolean)
})
const needsAttention = computed(() => props.deliveryInvalid || interrupted.value || taskStatus.value === 'blocked' || auditStatus.value === 'BLOCK')
const verificationLayers = computed(() => normalizeVerificationLayers(props.result?.verification_layers))
const capabilityCoverage = computed(() => normalizeCapabilityCoverage(props.result?.capability_coverage))
const resultTitle = computed(() => {
  if (taskStatus.value === 'failed') return '任务失败'
  if (taskStatus.value === 'cancelled') return '任务已停止'
  if (props.deliveryInvalid) return '交付材料待复核'
  if (taskStatus.value === 'blocked' || auditStatus.value === 'BLOCK') return '任务已阻断'
  if (props.guidanceOrigin && taskStatus.value === 'completed') return '文字修订完成'
  if (props.taskType === 'polish') return taskStatus.value === 'completed' ? '润色完成' : '润色状态待确认'
  if (props.taskType === 'writing' && !isGuidanceResult.value) return '历史文稿只读'
  return guidanceResultTitle(props.result?.verification_layers, props.result?.status, props.guided)
})
const showDocxLink = computed(() => Boolean(!isGuidanceResult.value && props.result?.docx_path))

const normalizedMessages = computed<NormalizedMessage[]>(() => {
  let activeAgent = normalizeAgentKey(props.stage, '', props.taskType)
  return props.messages.map((msg, index) => {
    const stage = msg.data?.stage || ''
    const section = msg.section || msg.data?.current_subtask || ''
    const inferredAgent = inferAgent(msg, stage, section, activeAgent)

    if (inferredAgent !== 'all') {
      activeAgent = inferredAgent
    }

    return normalizeMessage(msg, index, inferredAgent)
  })
})

const filteredAgentMessages = computed(() => {
  const list = selectedAgent.value === 'all'
    ? normalizedMessages.value
    : normalizedMessages.value.filter((item) => item.agent === selectedAgent.value)
  return list.slice(-80).reverse()
})

const agentCards = computed(() => agentTabs.value.map(tab => ({
  ...tab,
  count: tab.id === 'all' ? normalizedMessages.value.length : normalizedMessages.value.filter(m => m.agent === tab.id).length,
})).filter(tab => tab.id === 'all' || tab.count > 0))

const stageLabel = computed(() => {
  if (taskStatus.value === 'completed') return '流程已结束'
  if (props.result || interrupted.value) return resultTitle.value
  return stageLabelFromStage(props.stage)
})

watch(() => props.taskType, () => {
  selectedAgent.value = 'all'
})

function normalizeMessage(msg: RuntimeMessage, index: number, inferredAgent?: string): NormalizedMessage {
  const kind = msg.type || 'info'
  const stage = msg.data?.stage || ''
  const agent = inferredAgent || inferAgent(msg, stage, msg.section || msg.data?.current_subtask || '', 'all')
  const meta = agentMetaMap.value[agent] || { id: agent, label: '系统' }
  const progress = typeof msg.data?.progress === 'number' ? Math.round(msg.data.progress * 100) : null
  let section = msg.section || msg.data?.current_subtask || ''
  let text = msg.content || msg.data?.message || msg.message || ''
  if (props.taskType !== 'polish' && stage === 'done' && kind === 'progress') {
    const labels: Record<string, string> = {
      completed: '报告已生成', partial: '只交付了部分结果，请查看未解决项。', blocked: '已阻断，请查看本次诊断。',
    }
    section = text = labels[msg.data?.status || ''] || text
  }
  if (kind === 'result' && msg.data?.status) {
    text = msg.data.error_message || text || resultTitle.value
  }
  if (kind === 'error' && msg.data?.error_message) {
    text = msg.data.error_message
  }
  if (!text) {
    text = section || '无消息内容'
  }

  return {
    id: `${agent}-${kind}-${index}`,
    agent,
    agentLabel: meta.label,
    kind,
    text,
    section,
    progress,
    isCode: kind === 'code',
  }
}

function normalizeAgentKey(stage: string, section: string, taskType: TaskType): string {
  const stageKey = (stage || '').trim().toLowerCase()
  const sectionText = (section || '').trim()

  if (taskType !== 'polish') {
    const stages: Record<string, string> = {
      decomposition: 'breakdown', source: 'source', model_review: 'review', calculation: 'solve',
      result_verification: 'analysis', guidance: 'writing',
    }
    if (Object.prototype.hasOwnProperty.call(stages, stageKey)) return stages[stageKey]
    if (stageKey === 'breakdown' || sectionText.includes('题目拆解')) return 'breakdown'
    if (stageKey === 'modeling' || sectionText.includes('模型建立') || sectionText.includes('假设与建模') || sectionText.includes('终审回退建模')) return 'modeling'
    if (stageKey === 'review' || sectionText.includes('模型审查')) return 'review'
    if (stageKey === 'solve' || sectionText.includes('算法求解') || sectionText.includes('算法与编程求解') || sectionText.includes('终审回退算法求解')) return 'solve'
    if (stageKey === 'verification' || stageKey === 'analysis' || sectionText.includes('数值复核') || sectionText.includes('结果分析与验证') || sectionText.includes('终审回退数值复核')) return 'analysis'
    if (stageKey === 'charts' || sectionText.includes('图表与一致性')) return 'charts'
    if (stageKey === 'writing' || sectionText.includes('方案组织') || sectionText.includes('论文组织与润色') || sectionText.includes('论文撰写') || sectionText.includes('审查后修订')) return 'writing'
    if (stageKey === 'delivery_audit' || stageKey === 'final_audit' || sectionText.includes('可交付终审复核') || sectionText.includes('最终审查')) return 'final_audit'
    return 'all'
  }

  if (stageKey === 'breakdown' || sectionText.includes('题目拆解')) return 'breakdown'
  if (stageKey === 'consistency' || sectionText.includes('一致性')) return 'consistency'
  if (stageKey === 'recalculation' || sectionText.includes('复核')) return 'recalculation'
  if (stageKey === 'chart_consistency' || sectionText.includes('图文一致性') || sectionText.includes('图表')) return 'chart_consistency'
  if (stageKey === 'wording' || sectionText.includes('措辞') || sectionText.includes('修订')) return 'wording'
  return 'all'
}

function inferAgent(msg: RuntimeMessage, stage: string, section: string, fallbackAgent: string): string {
  const normalizedKey = normalizeAgentKey(stage, section, props.taskType)
  if (normalizedKey !== 'all') {
    return normalizedKey
  }

  if (msg.agent === 'writer') {
    return props.taskType === 'polish' ? 'wording' : 'writing'
  }
  if (msg.agent === 'coordinator') return 'breakdown'
  if (msg.agent === 'modeler') return 'modeling'
  if (msg.agent && agentMetaMap.value[msg.agent]) return msg.agent
  if (msg.agent === 'coder' && fallbackAgent !== 'all') {
    return fallbackAgent
  }
  if (msg.type === 'code' || (msg.type === 'result' && typeof msg.content === 'string')) {
    return fallbackAgent !== 'all' ? fallbackAgent : (props.taskType === 'polish' ? 'recalculation' : 'solve')
  }
  return 'all'
}

function stageLabelFromStage(stage: string) {
  const activeKey = normalizeAgentKey(stage, '', props.taskType)
  const active = agentMetaMap.value[activeKey]
  if (stage === 'done') return '流程已结束'
  return active?.label || '处理中…'
}

function getFileUrl(path: string) {
  // Published document links are rooted at the task, independent of WORK_DIR on the server.
  const filename = String(path || '').split(/[\\/]/).pop()
  if (!props.taskId || !filename || filename === '.' || filename === '..') return '#'
  return `/output/${encodeURIComponent(props.taskId)}/${encodeURIComponent(filename)}`
}

</script>

<style scoped>
.chat-container { display: grid; grid-template-columns: minmax(0, 1fr); width: min(100%, 780px); margin: 8px auto; font-size: 14px; color: var(--text); }
.progress-section, .result-card {
  background: #fff; border: 1px solid var(--line); padding: clamp(18px, 4vw, 30px);
  border-radius: 14px; box-shadow: var(--shadow-sm); overflow-wrap: anywhere;
}
.progress-info, .actions-bar, .agent-overview, .timeline-head, .result-files {
  display: flex; align-items: center; gap: 12px; flex-wrap: wrap;
}
.progress-info, .actions-bar { justify-content: space-between; }
.progress-info { font-weight: 600; font-size: 16px; }
.progress-bar { height: 6px; background: #e7edf7; border-radius: 3px; overflow: hidden; margin: 16px 0; }
.progress-fill { height: 100%; background: var(--blue); transition: width .25s ease; }
.result-card.blocked { border-color: #e3b494; }
.result-card h3 { font-size: 22px; margin-bottom: 15px; }
.result-note, .result-audit { margin: 10px 0; line-height: 1.65; color: var(--muted); }
.result-audit span { display: block; }
.result-error { background: #fff4ee; color: #922e16; padding: 10px 12px; border-radius: 8px; margin-bottom: 12px; }
details { margin-top: 18px; }
summary { cursor: pointer; color: var(--blue); font-weight: 550; padding: 5px 0; }
.trace { padding: 0 4px; }
.agent-overview { gap: 5px; margin: 14px 0; }
button { background: white; border-radius: 7px; border: 1px solid var(--line); cursor: pointer; padding: 8px 13px; }
.agent-card { padding: 6px 9px; font-size: 13px; }
.agent-card-count { color: var(--muted); }
.agent-card[aria-pressed=true], button:hover { background: #edf3ff; color: var(--blue); }
.timeline-list { max-height: 420px; overflow-y: auto; }
.timeline-item { padding: 12px 4px; border-top: 1px solid var(--line); overflow-wrap: anywhere; }
.timeline-head { font-weight: 600; font-size: 13px; margin-bottom: 4px; }
.timeline-head span { color: var(--muted); font-weight: 450; }
.timeline-text, .timeline-code { line-height: 1.6; white-space: pre-wrap; font-size: 13px; overflow-wrap: anywhere; }
.timeline-code { padding: 10px; background: #eff3f9; font-family: Consolas, monospace; }
.result-files { margin-top: 18px; gap: 10px; align-items: flex-start; }
.file-link { padding: 8px 12px; text-decoration: none; background: #f2f5fb; color: var(--blue); border-radius: 6px; font-weight: 550; }
.actions-bar { margin-top: 14px; }
.actions-bar button { padding: 10px 16px; font-weight: 550; color: var(--blue); }
.actions-bar .danger { color: #ad241d; }
.actions-bar button:disabled { opacity: .6; cursor: not-allowed; }

.verification-layers {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
  max-width: 620px;
  margin: 0 auto 18px;
  text-align: left;
}

.verification-layer {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 10px 12px;
  border: 1px solid rgba(100, 116, 139, 0.24);
  border-radius: 8px;
  background: rgba(248, 250, 252, 0.78);
}

.verification-layer.positive {
  border-color: rgba(5, 150, 105, 0.35);
  color: #047857;
}

.verification-layer.negative {
  border-color: rgba(220, 38, 38, 0.35);
  color: #b91c1c;
}

.verification-layer.pending {
  border-color: rgba(245, 158, 11, 0.4);
  color: #92400e;
}

.verification-layer-label {
  color: var(--text-secondary);
  font-size: 0.78rem;
}

.capability-coverage {
  max-width: 720px;
  margin: 0 auto 18px;
  text-align: left;
}

.capability-coverage h4 {
  margin: 0 0 10px;
  color: var(--text-primary);
}

.capability-item {
  margin-top: 8px;
  padding: 12px 14px;
  border: 1px solid rgba(100, 116, 139, 0.24);
  border-radius: 8px;
  background: rgba(248, 250, 252, 0.78);
}

.capability-item.positive { border-color: rgba(5, 150, 105, 0.35); }
.capability-item.negative { border-color: rgba(220, 38, 38, 0.35); }
.capability-item.pending { border-color: rgba(245, 158, 11, 0.4); }

.capability-heading {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: 12px;
}

.capability-item p,
.capability-item ul {
  margin: 7px 0 0;
  font-size: 0.84rem;
}

.capability-item ul {
  padding-left: 18px;
}

.capability-missing { color: #b91c1c; }
.capability-recovery { color: #047857; }

@media (max-width: 640px) {
  .verification-layers {
    grid-template-columns: 1fr;
  }
}

</style>
