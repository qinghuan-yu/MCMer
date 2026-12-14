<template>
  <div class="paper-container">
    <!-- 顶部导航 -->
    <div class="paper-header">
      <button class="back-btn" @click="$emit('back')">← 返回历史</button>
      <div class="paper-info">
        <span class="paper-title">{{ origin ? '文字修订稿' : isGuidance ? '建模指导方案' : '文稿预览' }}</span>
        <span v-if="paperVersion > 1" class="version-badge">
          v{{ paperVersion }}
        </span>
      </div>
      <div v-if="!loading && !error" class="header-actions">
        <a v-if="origin" class="btn-download" :download="taskId + '-wording.md'"
          :href="`/output/${encodeURIComponent(taskId)}/res.md`">下载修订稿 MD</a>
        <WorkspaceDownload v-if="origin" :key="origin.task_id" :filename="origin.task_id + '-workspace.zip'"
          :href="`/api/tasks/${encodeURIComponent(origin.task_id)}/workspace.zip`">下载原任务复算包</WorkspaceDownload>
        <WorkspaceDownload v-else-if="isGuidance" :key="taskId" :filename="taskId + '-workspace.zip'"
          :href="`/api/tasks/${encodeURIComponent(props.taskId)}/workspace.zip`">下载工作区 ZIP</WorkspaceDownload>
        <a v-if="isGuidance" class="btn-download" :href="'#task/' + encodeURIComponent(taskId)">结果与补件</a>
        <button class="btn-revise" @click="showRevisePanel = !showRevisePanel">
          在线润色文字
        </button>
      </div>
    </div>

    <!-- 加载 -->
    <div v-if="loading" class="loading-state">
      <div class="spinner"></div>
      <span>加载方案...</span>
    </div>

    <!-- 错误 -->
    <div v-else-if="error" class="error-state">
      <div class="error-icon">❌</div>
      <p>{{ error }}</p>
      <button @click="$emit('back')">返回</button>
    </div>

    <!-- 论文内容 -->
    <div v-else class="paper-layout">
      <!-- 左侧：论文预览 -->
      <div class="paper-preview">
        <RevisionNotice v-if="origin" :origin="origin" :digest="digest" />
        <div class="paper-toolbar">
          <span class="section-label">{{ origin ? '修订稿预览' : '方案预览' }}</span>
          <div class="version-selector" v-if="!isGuidance && versions.length > 1">
            <label>版本:</label>
            <select v-model="selectedVersion" @change="loadVersion">
              <option v-for="v in versions" :key="v" :value="v">
                v{{ v }}{{ v === latestVersion ? ' (最新)' : '' }}
              </option>
            </select>
          </div>
        </div>
        <div class="paper-content markdown-body" v-html="renderedPaper"></div>
      </div>

      <!-- 右侧：修订面板 -->
      <div v-if="showRevisePanel" class="revise-panel">
        <div class="revise-panel-header">
          <h3>在线润色文字</h3>
          <button class="close-btn" @click="showRevisePanel = false">✕</button>
        </div>

        <div class="original-question" v-if="question">
          <strong>原始题目:</strong>
          <p>{{ question.slice(0, 200) }}{{ question.length > 200 ? '...' : '' }}</p>
        </div>

        <div v-if="protectedPaper" class="wording-picks">
          <strong>可修改的标题和说明</strong>
          <p>选择下列一种写法填入要求。数学内容、证据和适用条件保持原文。</p>
          <div v-for="(choices, line) in wordingOptions" :key="line">
            <small>{{ line }}</small>
            <button v-for="choice in choices" :key="choice" type="button"
              @click="feedback = '只把整行「' + line + '」改为「' + choice + '」，其余内容保持原样。'">{{ choice }}</button>
          </div>
        </div>
        <label class="input-label" for="wording-request">你的修改建议</label>
        <textarea
          v-model="feedback"
          id="wording-request"
          :placeholder="protectedPaper ? '例如，将“可信度摘要”改为“验证摘要”。' : '例如，简化摘要措辞。'"
          :rows="protectedPaper ? 4 : 10"
          class="revise-textarea"
        ></textarea>

        <div class="revise-hints">
          <p>在线润色会向模型服务商发送文稿并按服务商计费。</p>
          <p v-if="protectedPaper">若要修改题面或数据，请在原任务中使用“结果与补件”重新建模。</p>
        </div>

        <label v-if="!protectedPaper" class="checkbox-label">
          <input type="checkbox" v-model="reviseWithCode" />
          同时让代码手重新执行相关代码
        </label>

        <label class="input-label">修订模式</label>
        <BaseSelect v-model="workflowMode" :options="workflowModeOptions" />

        <button
          class="submit-revise-btn"
          :disabled="!feedback.trim() || submitting"
          @click="submitRevise"
        >
          <span v-if="submitting" class="spinner-small"></span>
          {{ submitting ? '提交中...' : '提交在线润色' }}
        </button>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, watch, onMounted } from 'vue'
import { Marked } from 'marked'
import markedKatex from 'marked-katex-extension'
import 'katex/dist/katex.min.css'
import BaseSelect from './ui/BaseSelect.vue'
import WorkspaceDownload from './WorkspaceDownload.vue'
import RevisionNotice from './RevisionNotice.vue'
import { workflowModeOptions, type WorkflowMode } from '../constants/workflowModes'

const props = defineProps<{
  taskId: string
  submitting?: boolean
  edit?: boolean
}>()

const emit = defineEmits<{
  back: []
  revise: [taskId: string, feedback: string, reviseCode: boolean, workflowMode: WorkflowMode]
  newTask: []
}>()

const loading = ref(true)
const error = ref('')
const paperContent = ref('')
const question = ref('')
const paperVersion = ref(1)
const latestVersion = ref(1)

const showRevisePanel = ref(!!props.edit)
const origin = ref<{ task_id: string; status: string }>()
const digest = ref('')
const wordingOptions = ref<Record<string, string[]>>({})
const feedback = ref('')
const reviseWithCode = ref(false)
const workflowMode = ref<WorkflowMode>('standard')
const isGuidance = ref(false)
const protectedPaper = computed(() => isGuidance.value || !!origin.value)

// 版本选择
const versions = computed(() => {
  const v = [1]
  for (let i = 2; i <= latestVersion.value; i++) v.push(i)
  return v
})
const selectedVersion = ref(1)
const markdownRenderer = new Marked(
  markedKatex({
    nonStandard: true,
    throwOnError: false,
  })
)

// 渲染 Markdown
const renderedPaper = computed(() => {
  if (!paperContent.value) return '<p><em>暂无内容</em></p>'
  try {
    return markdownRenderer.parse(paperContent.value) as string
  } catch {
    return `<pre>${escapeHtml(paperContent.value)}</pre>`
  }
})

function escapeHtml(text: string): string {
  return text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
}

async function loadPaper(version?: number) {
  loading.value = true
  error.value = ''

  try {
    // 加载上下文
    const ctxRes = await fetch(`/api/history/${props.taskId}`)
    if (ctxRes.status === 409) throw new Error('报告或发布证据已变化，请重新核验。')
    if (!ctxRes.ok) throw new Error('任务不存在')
    const ctx = await ctxRes.json()
    isGuidance.value = ctx.primary_artifact_type === 'guidance'
    question.value = ctx.question || ''
    origin.value = ctx.guidance_origin
    digest.value = ctx.revision_sha256 || ''
    wordingOptions.value = ctx.wording_options || {}
    if (origin.value && (!ctx.paper_version || !ctx.latest_paper || !digest.value)) {
      throw new Error('这次文字修订尚无已发布的文稿。')
    }
    if (isGuidance.value) {
      const report = await fetch(`/api/tasks/${encodeURIComponent(props.taskId)}/guidance.md`)
      if (report.status === 409) throw new Error('报告或证据已变化，请重新核验。')
      if (!report.ok) throw new Error('无法读取本次发布的报告。')
      paperContent.value = await report.text()
      paperVersion.value = ctx.paper_version || 1
      return
    }
    paperVersion.value = ctx.paper_version || 1
    latestVersion.value = ctx.paper_version || 1
    paperContent.value = ctx.latest_guidance || ctx.guidance || ctx.latest_paper || ctx.paper || ''

    // 如果需要加载特定版本
    const ver = version || 1
    if (ver > 1 || version !== undefined) {
      const paperRes = await fetch(`/api/history/${props.taskId}/paper?version=${ver}`)
      if (paperRes.ok) {
        const data = await paperRes.json()
        paperContent.value = data.content || ''
      }
    }

    selectedVersion.value = ver
  } catch (e: any) {
    error.value = e.message || '加载失败'
  } finally {
    loading.value = false
  }
}

function loadVersion() {
  loadPaper(selectedVersion.value)
}

function submitRevise() {
  if (!feedback.value.trim() || props.submitting) return
  emit('revise', props.taskId, feedback.value.trim(), !protectedPaper.value && reviseWithCode.value, workflowMode.value)
}

watch(() => props.taskId, (newId) => {
  feedback.value = ''
  reviseWithCode.value = false
  showRevisePanel.value = !!props.edit
  if (newId) loadPaper()
})

onMounted(() => {
  if (props.taskId) loadPaper()
})
</script>

<style scoped>
.paper-container {
  max-width: 1400px;
  width: 100%;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  height: calc(100vh - 140px);
}

.paper-header {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  justify-content: space-between;
  align-items: center;
  padding: 8px 0 16px;
  border-bottom: 1px solid var(--border);
  margin-bottom: 16px;
}

.back-btn {
  background: none;
  border: none;
  color: var(--primary);
  cursor: pointer;
  font-size: 0.9rem;
}

.back-btn:hover { text-decoration: underline; }

.paper-info {
  display: flex;
  align-items: center;
  gap: 8px;
}

.paper-title {
  font-size: 0.95rem;
  font-weight: 700;
  color: var(--text);
}

.version-badge {
  background: rgba(99, 102, 241, 0.15);
  color: var(--primary);
  padding: 1px 10px;
  border-radius: 10px;
  font-size: 0.8rem;
  font-weight: 600;
}

.header-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: center;
}

.btn-download,
.btn-revise {
  padding: 8px 20px;
  border: none;
  border-radius: 8px;
  font-size: 0.9rem;
  cursor: pointer;
  transition: all 0.2s;
}

.btn-download {
  background: var(--bg-input);
  color: var(--text);
  border: 1px solid var(--border);
  text-decoration: none;
}

.btn-revise {
  background: linear-gradient(135deg, var(--primary), #a855f7);
  color: white;
}

.btn-download:hover,
.btn-revise:hover {
  transform: translateY(-1px);
  box-shadow: 0 4px 15px rgba(99, 102, 241, 0.3);
}

/* 加载 & 错误 */
.loading-state, .error-state {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 12px;
  color: var(--text-secondary);
}

.spinner {
  width: 32px; height: 32px;
  border: 3px solid var(--border);
  border-top-color: var(--primary);
  border-radius: 50%;
  animation: spin 0.8s linear infinite;
}
@keyframes spin { to { transform: rotate(360deg); } }

.error-icon { font-size: 2rem; }

/* 论文布局 */
.paper-layout {
  flex: 1;
  display: flex;
  gap: 16px;
  overflow: hidden;
}

.paper-preview {
  flex: 1;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.paper-toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 8px 0;
  margin-bottom: 8px;
}

.section-label {
  font-weight: 600;
}

.version-selector {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 0.85rem;
  color: var(--text-secondary);
}

.version-selector select {
  background: var(--bg-input);
  color: var(--text);
  border: 1px solid var(--border);
  border-radius: 4px;
  padding: 4px 8px;
}

.paper-content {
  flex: 1;
  overflow-y: auto;
  padding: 24px 32px;
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: 12px;
  line-height: 1.8;
}

/* Markdown 渲染样式 */
.markdown-body :deep(h1) { font-size: 1.6rem; margin: 24px 0 12px; border-bottom: 1px solid var(--border); padding-bottom: 8px; }
.markdown-body :deep(h2) { font-size: 1.3rem; margin: 20px 0 10px; }
.markdown-body :deep(h3) { font-size: 1.1rem; margin: 16px 0 8px; }
.markdown-body :deep(p) { margin: 10px 0; }
.markdown-body :deep(code) { background: var(--bg-input); padding: 2px 6px; border-radius: 4px; font-size: 0.9em; }
.markdown-body :deep(pre) { background: var(--bg-input); padding: 16px; border-radius: 8px; overflow-x: auto; }
.markdown-body :deep(pre code) { background: none; padding: 0; }
.markdown-body :deep(blockquote) { border-left: 3px solid var(--primary); padding-left: 16px; margin: 12px 0; color: var(--text-secondary); }
.markdown-body :deep(table) { border-collapse: collapse; width: 100%; margin: 12px 0; }
.markdown-body :deep(th), .markdown-body :deep(td) { border: 1px solid var(--border); padding: 8px 12px; text-align: left; }
.markdown-body :deep(th) { background: var(--bg-input); }
.markdown-body :deep(img) { max-width: 100%; border-radius: 8px; margin: 10px 0; }
.markdown-body :deep(.katex-display) { overflow-x: auto; overflow-y: hidden; padding: 8px 0; }
.markdown-body :deep(.katex) { font-size: 1.05em; }

/* 修订面板 */
.wording-picks {
  flex: 0 0 auto;
  margin-bottom: 14px;
  max-height: 210px;
  overflow-y: auto;
  font-size: .88rem;
  line-height: 1.5;
}
.wording-picks small { display: block; margin: 8px 0 4px; }
.wording-picks button {
  cursor: pointer;
  color: #0b514a;
  background: #f3f9f8;
  text-align: left;
  padding: 5px 8px;
  border-radius: 5px;
  border: 1px solid #bfded8;
  margin: 0 5px 4px 0;
}
.wording-picks button:hover { background: #deefec; }
.revise-panel {
  width: 380px;
  flex-shrink: 0;
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 20px;
  display: flex;
  flex-direction: column;
  overflow-y: auto;
}

.revise-panel-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 16px;
}

.revise-panel-header h3 {
  margin: 0;
  font-size: 1.1rem;
}

.close-btn {
  background: none;
  border: none;
  color: var(--text-secondary);
  font-size: 1.2rem;
  cursor: pointer;
}

.original-question {
  margin-bottom: 16px;
  font-size: 0.85rem;
  color: var(--text-secondary);
  background: var(--bg-input);
  padding: 10px;
  border-radius: 6px;
}

.original-question strong {
  display: block;
  margin-bottom: 4px;
  color: var(--text);
}

.original-question p {
  margin: 0;
  line-height: 1.4;
}

.input-label {
  display: block;
  font-weight: 600;
  margin-bottom: 8px;
}

.mode-select {
  width: 100%;
  margin-top: 8px;
}

.revise-textarea {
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

.revise-textarea:focus {
  outline: none;
  border-color: var(--primary);
}

.revise-hints {
  margin-top: 12px;
  font-size: 0.8rem;
  color: var(--text-secondary);
  background: rgba(99, 102, 241, 0.05);
  border-radius: 8px;
  padding: 10px 12px;
}

.revise-hints p { margin: 0 0 4px; font-weight: 500; }
.revise-hints ul { margin: 0; padding-left: 18px; }
.revise-hints li { margin: 2px 0; }

.checkbox-label {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 14px;
  font-size: 0.85rem;
  color: var(--text-secondary);
  cursor: pointer;
}

.submit-revise-btn {
  margin-top: 16px;
  padding: 12px;
  background: linear-gradient(135deg, var(--primary), #a855f7);
  color: white;
  border: none;
  border-radius: 8px;
  font-size: 1rem;
  font-weight: 600;
  cursor: pointer;
  transition: all 0.2s;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
}

.submit-revise-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.submit-revise-btn:hover:not(:disabled) {
  transform: translateY(-1px);
  box-shadow: 0 4px 15px rgba(99, 102, 241, 0.3);
}

.spinner-small {
  width: 16px; height: 16px;
  border: 2px solid rgba(255,255,255,0.3);
  border-top-color: white;
  border-radius: 50%;
  animation: spin 0.8s linear infinite;
}

@media (max-width: 1080px) {
  .paper-container {
    height: auto;
    min-height: calc(100dvh - 132px);
  }

  .paper-layout {
    flex-direction: column;
    overflow: visible;
  }

  .paper-preview {
    min-height: 0;
    overflow: visible;
  }

  .paper-content {
    max-height: none;
    overflow-y: visible;
  }

  .revise-panel {
    width: 100%;
    max-height: none;
    overflow: visible;
  }
}

@media (max-width: 720px) {
  .paper-container {
    min-height: calc(100dvh - 126px);
  }

  .paper-header {
    align-items: stretch;
    flex-direction: column;
    gap: 10px;
    padding-top: 0;
  }

  .paper-info {
    order: -1;
    justify-content: space-between;
  }

  .header-actions {
    display: grid;
  }

  .back-btn,
  .btn-download,
  .btn-revise {
    min-height: 42px;
    border-radius: 10px;
  }

  .back-btn {
    border: 1px solid var(--border);
    background: #ffffff;
  }

  .paper-toolbar {
    align-items: flex-start;
    flex-direction: column;
    gap: 8px;
  }

  .version-selector {
    width: 100%;
    justify-content: space-between;
  }

  .version-selector select {
    min-height: 38px;
  }

  .paper-content {
    padding: 18px 14px;
    border-radius: 10px;
    font-size: 0.95rem;
    line-height: 1.72;
  }

  .markdown-body :deep(h1) {
    font-size: 1.35rem;
  }

  .markdown-body :deep(h2) {
    font-size: 1.16rem;
  }

  .markdown-body :deep(h3) {
    font-size: 1.02rem;
  }

  .markdown-body :deep(table) {
    display: block;
    overflow-x: auto;
    white-space: nowrap;
  }

  .markdown-body :deep(th),
  .markdown-body :deep(td) {
    padding: 7px 9px;
  }

  .markdown-body :deep(pre) {
    padding: 12px;
  }

  .revise-panel {
    padding: 16px;
    border-radius: 10px;
  }

  .revise-panel-header h3 {
    font-size: 1rem;
  }

  .revise-textarea {
    min-height: 180px;
  }

  .submit-revise-btn {
    min-height: 46px;
  }
}

@media (max-width: 430px) {
  .paper-content {
    padding: 14px 12px;
  }

  .paper-title {
    overflow-wrap: anywhere;
  }

}
</style>
