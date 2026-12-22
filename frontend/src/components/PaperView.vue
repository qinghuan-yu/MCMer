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
        <a v-else-if="!isGuidance && paperContent" class="btn-download" :download="taskId + '-v' + paperVersion + '.md'"
          :href="`/output/${encodeURIComponent(taskId)}/${paperVersion === 1 ? 'res.md' : 'res_v' + paperVersion + '.md'}`">下载文稿 MD</a>
        <WorkspaceDownload v-if="origin" :key="origin.task_id" :filename="origin.task_id + '-workspace.zip'"
          :href="`/api/tasks/${encodeURIComponent(origin.task_id)}/workspace.zip`">下载原任务复算包</WorkspaceDownload>
        <WorkspaceDownload v-else-if="isGuidance" :key="taskId" :filename="taskId + '-workspace.zip'"
          :href="`/api/tasks/${encodeURIComponent(props.taskId)}/workspace.zip`">下载工作区 ZIP</WorkspaceDownload>
        <a v-if="isGuidance" class="btn-download" :href="'#task/' + encodeURIComponent(taskId)">查看建模项目</a>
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
          <span class="section-label">{{ origin ? '修订稿预览' : isGuidance ? '方案预览' : '历史文稿只读' }}</span>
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

    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, watch, onMounted } from 'vue'
import { Marked } from 'marked'
import markedKatex from 'marked-katex-extension'
import 'katex/dist/katex.min.css'
import WorkspaceDownload from './WorkspaceDownload.vue'
import RevisionNotice from './RevisionNotice.vue'

const props = defineProps<{
  taskId: string
}>()

defineEmits<{ back: [] }>()

const loading = ref(true)
const error = ref('')
const paperContent = ref('')
const paperVersion = ref(1)
const latestVersion = ref(1)

const origin = ref<{ task_id: string; status: string }>()
const digest = ref('')
const isGuidance = ref(false)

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
    origin.value = ctx.guidance_origin
    digest.value = ctx.revision_sha256 || ''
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
    latestVersion.value = ctx.paper_version || 1
    const ver = version ?? latestVersion.value
    if (ver === 1) {
      paperContent.value = ctx.paper || ctx.latest_paper || ''
    } else if (ver === latestVersion.value) {
      paperContent.value = ctx.latest_paper || ''
    } else {
      const paperRes = await fetch(`/api/history/${encodeURIComponent(props.taskId)}/paper?version=${ver}`)
      if (!paperRes.ok) throw new Error('无法读取所选版本。')
      paperContent.value = (await paperRes.json()).content || ''
    }
    if (!paperContent.value) throw new Error('没有可读取的历史文稿。')
    paperVersion.value = selectedVersion.value = ver
  } catch (e: any) {
    error.value = e.message || '加载失败'
  } finally {
    loading.value = false
  }
}

function loadVersion() {
  loadPaper(selectedVersion.value)
}

watch(() => props.taskId, (newId) => {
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

.btn-download {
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

.btn-download:hover {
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
  .btn-download {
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
