<template>
  <div class="history-container">
    <div class="history-header">
      <h2>历史项目</h2>
      <span class="task-count">共 {{ tasks.length }} 个项目</span>
    </div>

    <!-- 加载状态 -->
    <div v-if="loading" class="loading-state">
      <div class="spinner"></div>
      <span>加载中...</span>
    </div>

    <!-- 空状态 -->
    <div v-else-if="tasks.length === 0" class="empty-state">
      <h3>还没有历史项目</h3>
      <p>提交题目后，你可以在这里继续编辑草稿或查看结果。</p>
    </div>

    <!-- 任务列表 -->
    <div v-else class="task-list">
      <div
        v-for="task in tasks"
        :key="task.task_id"
        class="task-card"
        :class="{
          'has-paper': task.has_paper,
          'is-revision': task.is_revision,
        }"
      >
        <div class="task-card-header">
          <div class="task-title-block">
            <span v-if="task.offline_example" class="revision-badge">离线示例</span>
            <span v-if="task.guidance_origin" class="revision-badge">文字修订</span>
            <span v-else-if="task.is_revision && task.modeling_mode !== 'guided'" class="revision-badge">修订</span>
            <span class="task-title">{{ getProjectTitle(task) }}</span>
          </div>
        </div>

        <div class="task-question" v-if="task.question">
          {{ task.question }}
        </div>
        <div class="task-question" v-else>
          <em>无题目信息</em>
        </div>

        <div class="task-meta">
          <span v-if="task.status" class="meta-item task-status" :class="task.status">
            {{ task.publication_invalid ? '交付材料待复核' : statusMap[task.status] || task.status }}
          </span>
          <span v-if="task.created_at" class="meta-item">
            {{ formatDate(task.created_at) }}
          </span>
          <span v-if="task.revision_count > 0" class="meta-item warning">
            {{ task.revision_count }} 次修订
          </span>
        </div>

        <div class="task-actions">
          <button
            class="btn-open"
            @click.stop="openTask(task)"
          >
            {{ task.needs_reconciliation ? '打开项目核对账单' : task.modeling_mode === 'guided' && task.status === 'pending' ? '继续核对' : '打开项目' }}
          </button>
          <button
            v-if="task.can_stop"
            class="btn-stop"
            :disabled="stoppingTaskId === task.task_id"
            @click.stop="stopTask(task)"
          >
            {{ stoppingTaskId === task.task_id ? '停止中...' : '停止任务' }}
          </button>
          <button
            v-if="task.has_paper"
            class="btn-view"
            @click.stop="$emit('viewPaper', task.task_id)"
          >
            {{ task.guidance_origin ? '查看修订稿' : '查看方案' }}
          </button>
          <button v-if="task.task_type !== 'polish' && !task.needs_reconciliation && !['pending', 'running'].includes(task.status)"
            class="btn-view" @click.stop="expandedId = expandedId === task.task_id ? '' : task.task_id">
            {{ expandedId === task.task_id ? '收起结果' : '结果与补件' }}
          </button>
          <details v-if="task.has_paper || task.can_delete !== false" class="more-actions">
            <summary>更多操作</summary>
            <div>
          <button
            v-if="task.has_paper"
            class="btn-revise"
            @click.stop="startRevise(task)"
          >
            在线润色文字
          </button>
          <WorkspaceDownload v-if="task.has_paper && task.guidance_origin" :filename="task.guidance_origin.task_id + '-workspace.zip'"
            :href="`/api/tasks/${encodeURIComponent(task.guidance_origin.task_id)}/workspace.zip`">下载原任务复算包</WorkspaceDownload>
          <WorkspaceDownload v-else-if="task.has_paper && task.task_type !== 'polish'" :filename="task.task_id + '-workspace.zip'"
            :href="`/api/tasks/${encodeURIComponent(task.task_id)}/workspace.zip`">下载工作区</WorkspaceDownload>
          <button
            v-if="task.can_delete !== false"
            class="btn-delete"
            :disabled="deletingTaskId === task.task_id"
            @click.stop="deleteTask(task)"
          >
            {{ deletingTaskId === task.task_id ? '删除中...' : '删除项目' }}
          </button>
            </div>
          </details>
          <span v-if="!task.has_paper && task.status === 'failed'" class="hint-text">
            任务未完成，无可用方案
          </span>
        </div>
        <div v-if="expandedId === task.task_id" @click.stop @keydown.stop>
          <TaskDelivery :task-id="task.task_id" :status="task.status" :loading="!!submitting"
            @remodel="(id, question, file) => emit('remodel', id, question, file)" />
        </div>
      </div>
    </div>

    <!-- 修订对话框 -->
    <div v-if="showReviseDialog" class="dialog-overlay" @click.self="closeReviseDialog">
      <div class="dialog-card">
        <h3>在线润色文字</h3>
        <p class="dialog-subtitle">
          润色任务会向模型服务商发送文稿并按服务商计费。修改题面和数据请使用“结果与补件”。
        </p>
        <textarea
          v-model="reviseFeedback"
          placeholder="例如，简化摘要措辞，统一术语和符号说明。"
          rows="8"
          class="revise-input"
        ></textarea>
        <label class="checkbox-label mode-label">
          修订模式
          <BaseSelect v-model="workflowMode" :options="workflowModeOptions" />
        </label>
        <div class="dialog-actions">
          <button class="btn-cancel" @click="closeReviseDialog">取消</button>
          <button
            class="btn-submit"
            :disabled="!reviseFeedback.trim()"
            @click="submitRevise"
          >
            提交在线润色
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, onMounted } from 'vue'
import BaseSelect from './ui/BaseSelect.vue'
import TaskDelivery from './TaskDelivery.vue'
import WorkspaceDownload from './WorkspaceDownload.vue'
import { workflowModeOptions, type WorkflowMode } from '../constants/workflowModes'

interface HistoryTask {
  task_id: string
  question: string
  status: string
  task_type: 'guidance' | 'writing' | 'polish'
  workflow_mode?: WorkflowMode
  created_at: string
  has_paper: boolean
  has_guidance?: boolean
  has_notebook: boolean
  revision_count: number
  is_revision: boolean
  parent_task_id: string
  can_stop?: boolean
  can_delete?: boolean
  offline_example?: string
  modeling_mode?: 'automatic' | 'guided'
  needs_reconciliation?: boolean
  publication_invalid?: boolean
  guidance_origin?: { task_id: string; status: string }
}

defineProps<{ submitting?: boolean }>()
const expandedId = ref('')
const emit = defineEmits<{
  remodel: [taskId: string, question: string, file?: File]
  openProject: [task: HistoryTask]
  viewPaper: [taskId: string, edit?: boolean]
  revise: [taskId: string, feedback: string, reviseCode: boolean, workflowMode: WorkflowMode]
  newTask: []
}>()

const tasks = ref<HistoryTask[]>([])
const loading = ref(true)
const deletingTaskId = ref('')
const stoppingTaskId = ref('')

// 修订对话框
const showReviseDialog = ref(false)
const reviseTargetId = ref('')
const reviseFeedback = ref('')
const workflowMode = ref<WorkflowMode>('standard')

const statusMap: Record<string, string> = {
  pending: '等待中',
  running: '运行中',
  partial: '部分子题已完成',
  blocked: '流程已阻断',
  completed: '流程已结束',
  failed: '失败',
  cancelled: '已取消',
}

function formatDate(isoStr: string): string {
  if (!isoStr) return ''
  try {
    const d = new Date(isoStr)
    return d.toLocaleString('zh-CN', {
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
    })
  } catch {
    return isoStr
  }
}

function startRevise(task: HistoryTask) {
  if (task.task_type !== 'polish' || task.guidance_origin) {
    emit('viewPaper', task.task_id, true)
    return
  }
  reviseTargetId.value = task.task_id
  reviseFeedback.value = ''
  workflowMode.value = task.workflow_mode || 'standard'
  showReviseDialog.value = true
}

function getProjectTitle(task: HistoryTask) {
  if (task.task_type === 'polish') {
    return task.is_revision ? '润色修订项目' : '论文润色项目'
  }
  if (task.modeling_mode === 'guided') return task.is_revision ? '确认建模 · 重算' : '确认建模'
  if (task.offline_example) return '固定回放'
  return task.is_revision ? '方案修订项目' : '自动建模'
}

function openTask(task: HistoryTask) {
  emit('openProject', task)
}

function closeReviseDialog() {
  showReviseDialog.value = false
}

function submitRevise() {
  if (!reviseFeedback.value.trim()) return
  emit('revise', reviseTargetId.value, reviseFeedback.value.trim(), false, workflowMode.value)
  showReviseDialog.value = false
}

async function loadHistory() {
  const res = await fetch('/api/history')
  const text = await res.text()
  let data: any = {}
  if (text) {
    try {
      data = JSON.parse(text)
    } catch {
      data = {}
    }
  }

  if (!res.ok) {
    throw new Error(data.detail || data.message || text || `加载历史失败 (HTTP ${res.status})`)
  }

  tasks.value = data.tasks || []
}

async function deleteTask(task: HistoryTask) {
  const confirmed = window.confirm('删除后将移除该项目的工作目录、方案和消息记录，是否继续？')
  if (!confirmed) return

  deletingTaskId.value = task.task_id
  try {
    const res = await fetch(`/api/history/${task.task_id}`, { method: 'DELETE' })
    if (!res.ok) {
      const data = await res.json().catch(() => ({}))
      throw new Error(data.detail || '删除失败')
    }
    tasks.value = tasks.value.filter((item) => item.task_id !== task.task_id)
  } catch (error) {
    console.error('删除历史项目失败:', error)
    window.alert(error instanceof Error ? error.message : '删除失败，请重试')
  } finally {
    deletingTaskId.value = ''
  }
}

async function stopTask(task: HistoryTask) {
  const confirmed = window.confirm('停止后当前运行中的任务会被中断，是否继续？')
  if (!confirmed) return

  stoppingTaskId.value = task.task_id
  try {
    const res = await fetch(`/api/tasks/${task.task_id}`, { method: 'DELETE' })
    if (!res.ok) {
      const data = await res.json().catch(() => ({}))
      throw new Error(data.detail || '停止任务失败')
    }

    // Cancellation can leave a request awaiting a provider bill. Use the saved task actions.
    await loadHistory()
  } catch (error) {
    console.error('停止任务失败:', error)
    window.alert(error instanceof Error ? error.message : '停止任务失败，请重试')
  } finally {
    stoppingTaskId.value = ''
  }
}

onMounted(async () => {
  try {
    await loadHistory()
  } catch (e) {
    console.error('加载历史失败:', e)
  } finally {
    loading.value = false
  }
})
</script>

<style scoped>
.history-container {
  display: flex;
  flex-direction: column;
  max-width: 900px;
  width: 100%;
  margin: 0 auto;
  padding: 16px 0;
}

.history-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 20px;
}

.history-header h2 {
  font-size: 1.3rem;
}

.task-count {
  font-size: 0.85rem;
  color: var(--text-secondary);
}

.loading-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 12px;
  padding: 60px;
  color: var(--text-secondary);
}

.spinner {
  width: 32px;
  height: 32px;
  border: 3px solid var(--border);
  border-top-color: var(--primary);
  border-radius: 50%;
  animation: spin 0.8s linear infinite;
}

@keyframes spin { to { transform: rotate(360deg); } }

.empty-state {
  text-align: center;
  padding: 60px 20px;
  background: var(--bg-card);
  border-radius: 12px;
  border: 1px solid var(--border);
}

.empty-icon { font-size: 3rem; margin-bottom: 12px; }
.empty-state h3 { margin-bottom: 8px; }
.empty-state p { color: var(--text-secondary); margin-bottom: 20px; }

.task-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding-right: 2px;
}

.task-card {
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 16px 20px;
  overflow-wrap: anywhere;
  transition: border-color .15s;
}

.task-card:hover,
.task-card:focus-visible {
  border-color: #b1c5e8;
}

.task-card.has-paper {
  border-color: #dbe2ee;
}

.task-card.is-revision {
  border-color: #dbe2ee;
}

.task-card-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 8px;
}

.task-title-block {
  display: flex;
  align-items: center;
  gap: 8px;
}

.task-title {
  font-size: 0.94rem;
  font-weight: 700;
  color: var(--text);
}

.revision-badge {
  background: rgba(245, 158, 11, 0.2);
  color: var(--warning);
  padding: 1px 8px;
  border-radius: 10px;
  font-size: 0.75rem;
  font-weight: 600;
}

.task-status {
  font-size: 0.8rem;
  padding: 2px 10px;
  border-radius: 10px;
  background: var(--bg-input);
}

.task-status.completed {
  background: rgba(34, 197, 94, 0.15);
  color: var(--success);
}

.task-status.failed {
  background: rgba(239, 68, 68, 0.15);
  color: var(--error);
}

.task-status.running {
  background: rgba(59, 130, 246, 0.15);
  color: var(--info);
}

.task-question {
  font-size: 0.9rem;
  color: var(--text);
  margin-bottom: 10px;
  line-height: 1.5;
  display: -webkit-box;
  line-clamp: 2;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.task-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  margin-bottom: 12px;
}

.meta-item {
  font-size: 0.8rem;
  color: var(--text-secondary);
}

.meta-item.success { color: var(--success); }
.meta-item.info { color: var(--info); }
.meta-item.warning { color: var(--warning); }
.meta-item.muted { color: var(--text-secondary); opacity: 0.6; }

.more-actions { min-width: 0; margin-left: auto; font-size: 14px; }
.more-actions summary { cursor: pointer; padding: 8px; color: var(--muted); text-align: right; }
.more-actions > div { display: flex; align-items: flex-start; flex-wrap: wrap; gap: 10px; margin-top: 8px; }
.task-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
}

.btn-open,
.btn-stop,
.btn-view,
.btn-revise,
.btn-download,
.btn-delete {
  padding: 6px 16px;
  border: 1px solid transparent;
  border-radius: 6px;
  font-size: 0.85rem;
  font-weight: 500;
  cursor: pointer;
  transition: all 0.2s;
}

.btn-open {
  background: rgba(36, 78, 168, 0.1);
  color: var(--blue);
}

.btn-open:hover {
  background: rgba(36, 78, 168, 0.16);
}

.btn-stop {
  background: rgba(245, 158, 11, 0.12);
  color: #c2410c;
  border-color: rgba(245, 158, 11, 0.24);
}

.btn-stop:hover:not(:disabled) {
  background: rgba(245, 158, 11, 0.18);
}

.btn-view {
  background: var(--bg-input);
  color: var(--text);
}

.btn-view:hover {
  background: var(--border);
}

.btn-revise {
  background: rgba(245, 158, 11, 0.12);
  color: #c2410c;
  border-color: rgba(245, 158, 11, 0.24);
}

.btn-revise:hover {
  background: rgba(245, 158, 11, 0.18);
}

.btn-download {
  background: rgba(36, 78, 168, 0.1);
  color: var(--blue);
  text-decoration: none;
}

.btn-download:hover {
  background: rgba(36, 78, 168, 0.16);
}

.btn-delete {
  background: #dc2626;
  color: #fff;
  border: 1px solid #dc2626;
}

.btn-delete:hover:not(:disabled) {
  background: #b91c1c;
  border-color: #b91c1c;
}

.btn-delete:disabled,
.btn-stop:disabled {
  cursor: not-allowed;
  opacity: 0.62;
}

.hint-text {
  font-size: 0.8rem;
  color: var(--text-secondary);
  font-style: italic;
}

/* 对话框 */
.dialog-overlay {
  position: fixed;
  inset: 0;
  background: rgba(0, 0, 0, 0.6);
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: 100;
}

.dialog-card {
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: 16px;
  padding: 28px;
  width: 90%;
  max-width: 600px;
}

.dialog-card h3 {
  margin-bottom: 4px;
}

.dialog-subtitle {
  color: var(--text-secondary);
  font-size: 0.85rem;
  margin-bottom: 16px;
}

.revise-input {
  width: 100%;
  background: var(--bg-input);
  border: 1px solid var(--border);
  border-radius: 8px;
  color: var(--text);
  padding: 12px;
  font-size: 0.9rem;
  font-family: inherit;
  line-height: 1.5;
  resize: vertical;
}

.revise-input:focus {
  outline: none;
  border-color: var(--primary);
}

.checkbox-label {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 12px;
  font-size: 0.85rem;
  color: var(--text-secondary);
  cursor: pointer;
}

.mode-label {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 8px;
}

.mode-select {
  min-width: 220px;
}

.dialog-actions {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
  margin-top: 20px;
}

.btn-cancel, .btn-submit {
  padding: 8px 24px;
  border: 1px solid transparent;
  border-radius: 8px;
  font-size: 0.9rem;
  font-weight: 600;
  cursor: pointer;
  transition: all 0.2s;
}

.btn-cancel {
  background: #ffffff;
  color: var(--text);
  border-color: var(--border);
}

.btn-submit {
  background: var(--blue);
  color: #ffffff;
  border-color: var(--blue);
}

.btn-submit:disabled {
  background: rgba(36, 78, 168, 0.28);
  border-color: rgba(36, 78, 168, 0.18);
  color: rgba(255, 255, 255, 0.9);
  cursor: not-allowed;
  opacity: 1;
}

.btn-submit:hover:not(:disabled) {
  transform: translateY(-1px);
  background: var(--blue-dark);
  border-color: var(--blue-dark);
}

.action-btn {
  padding: 12px 32px;
  border: none;
  border-radius: 8px;
  font-size: 1rem;
  font-weight: 600;
  cursor: pointer;
  transition: all 0.2s;
}

.action-btn.primary {
  background: linear-gradient(135deg, var(--primary), #a855f7);
  color: white;
}

.action-btn.primary:hover {
  transform: translateY(-1px);
  box-shadow: 0 4px 20px rgba(99, 102, 241, 0.4);
}

@media (max-width: 720px) {
  .history-container {
    padding: 4px 0 20px;
  }

  .history-header {
    align-items: flex-start;
    flex-direction: column;
    gap: 6px;
    margin-bottom: 14px;
  }

  .history-header h2 {
    font-size: 1.15rem;
  }

  .loading-state,
  .empty-state {
    padding: 42px 16px;
  }

  .task-card {
    padding: 14px;
    border-radius: 10px;
  }

  .task-title-block {
    min-width: 0;
    align-items: flex-start;
  }

  .task-title {
    line-height: 1.35;
  }

  .task-question {
    -webkit-line-clamp: 3;
    line-clamp: 3;
  }

  .task-meta {
    gap: 8px;
  }

  .meta-item {
    display: inline-flex;
    max-width: 100%;
    overflow-wrap: anywhere;
  }

  .task-actions {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 8px;
  }

  .btn-open,
  .btn-stop,
  .btn-view,
  .btn-revise,
  .btn-download,
  .btn-delete {
    width: 100%;
    min-height: 40px;
    padding: 8px 10px;
    font-size: 0.84rem;
  }

  .hint-text {
    grid-column: 1 / -1;
  }

  .dialog-overlay {
    align-items: flex-end;
    padding: 12px;
  }

  .dialog-card {
    width: 100%;
    max-width: none;
    max-height: min(86dvh, 720px);
    overflow-y: auto;
    padding: 20px 16px calc(16px + env(safe-area-inset-bottom));
    border-radius: 16px;
  }

  .revise-input {
    min-height: 190px;
  }

  .dialog-actions {
    display: grid;
    grid-template-columns: 1fr 1fr;
  }

  .btn-cancel,
  .btn-submit {
    width: 100%;
    padding-inline: 12px;
  }
}

@media (max-width: 430px) {
  .task-actions, .dialog-actions { grid-template-columns: minmax(0,1fr) minmax(0,1fr); }
  .more-actions[open] { grid-column: 1 / -1; width: 100%; }

  .revision-badge {
    flex: 0 0 auto;
  }
}
</style>
