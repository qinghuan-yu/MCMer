<template>
  <section class="settings-page">
    <div class="settings-shell" data-layout-anchor="settings-shell">
      <header class="page-header">
        <div>
          <h1>AI 设置</h1>
          <p class="page-desc">请 AI 拟方案、调用计算工具或解读结果时需要配置。本地计算无需密钥。</p>
        </div>
        <button class="page-action" @click="$emit('new-task')">返回首页</button>
      </header>

      <div class="page-grid">
        <ApiKeySettings @saved="refreshEffectiveModels" />

        <section class="model-card">
          <div class="card-head model-head">
            <h2>方案与解读</h2>
            <p class="model-hint">新项目只使用官方 DeepSeek Flash，发送前会列出内容和费用。</p>
          </div>

          <div v-if="saveMsg" role="status" class="save-toast" :class="saveType">{{ saveMsg }}</div>

          <section aria-label="方案与解读当前模型" class="selection" aria-live="polite">
            <span>当前拆题模型</span>
            <strong>{{ ready ? activeStages[0]?.model || '未配置' : '读取中…' }}</strong>
            <small v-if="ready && form.COORDINATOR_MODEL !== saved.COORDINATOR_MODEL">
              待保存　{{ form.COORDINATOR_MODEL || '恢复默认模型' }}
            </small>
            <button v-if="ready && activeStages[0]?.model !== flash && form.COORDINATOR_MODEL !== flash"
              class="choose" type="button" :disabled="saving" @click="form.COORDINATOR_MODEL = flash">
              选择 DeepSeek Flash
            </button>
          </section>

          <details>
            <summary>默认模型与旧项目设置</summary>
            <section aria-label="当前生效模型" class="effective-models" aria-live="polite">
              <h3>当前生效模型</h3>
              <dl v-if="ready">
                <div v-for="stage in activeStages" :key="stage.label">
                  <dt>{{ stage.label }}</dt>
                  <dd>
                    <strong>{{ stage.model || '未配置' }}</strong>
                    <small v-if="stage.key">
                      {{ stage.source === 'runtime' ? '网页设置' : '环境配置' }} · {{ stage.key }}
                    </small>
                    <small v-if="stage.configured_model && stage.configured_model !== stage.model">
                      兼容端点已转换原模型 {{ stage.configured_model }}
                    </small>
                  </dd>
                </div>
              </dl>
              <p class="model-hint">旧项目的自动建模会向对应服务商发送题面、相关数据和工具调用上下文。</p>
            </section>

            <div class="model-stack">
              <div class="field-group" v-for="field in modelFields" :key="field.key">
                <label>{{ field.label }}</label>
                <BaseSelect v-model="form[field.key]" :disabled="!ready || saving"
                  :options="[{ value: '', label: field.fallback }, ...modelOptions]" />
              </div>
              <p class="model-hint">优先使用网页中的专用模型，其次是网页默认模型。清除这两项并保存后，恢复环境中的专用或默认模型。</p>
            </div>
          </details>

          <div class="model-actions">
            <button class="btn-primary" @click="saveModels" :disabled="!ready || saving || !changes.length">
              <span v-if="saving" class="spinner"></span>
              {{ saving ? '保存中...' : '保存模型设置' }}
            </button>
          </div>
        </section>
      </div>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import ApiKeySettings from './settings/ApiKeySettings.vue'
import BaseSelect from './ui/BaseSelect.vue'

defineEmits<{ 'new-task': [] }>()

const flash = 'deepseek/deepseek-flash'
const models = ref<Array<{ id: string; name: string; provider: string }>>([])
const modelFields = [
  { key: 'DEFAULT_MODEL', label: '默认模型', fallback: '使用 .env 配置' },
  { key: 'COORDINATOR_MODEL', label: '拆题模型', fallback: '不单独指定' },
  { key: 'MODELER_MODEL', label: '建模与审核模型', fallback: '不单独指定' },
  { key: 'WRITER_MODEL', label: '写作手模型', fallback: '不单独指定' },
] as const
const form = reactive(Object.fromEntries(modelFields.map(({ key }) => [key, ''])))
const saved = ref<Record<string, string>>({})
const changes = computed(() => modelFields.filter(({ key }) => form[key] !== saved.value[key]))
type StageModel = { model: string; configured_model: string; source: string; key: string }
const activeStages = ref<Array<StageModel & { label: string }>>([])
const ready = ref(false)
const saving = ref(false)
const saveMsg = ref('')
const saveType = ref<'success' | 'error'>('success')

const modelOptions = computed(() => models.value.map((model) => ({
  value: model.id,
  label: `${model.name} (${model.provider})`,
})))

function inferProvider(modelId: string): string {
  const raw = (modelId || '').split('/', 1)[0]?.toLowerCase() || 'custom'
  const labelMap: Record<string, string> = {
    openai: 'OpenAI',
    anthropic: 'Anthropic',
    deepseek: 'DeepSeek',
    mimo: 'MiMo',
    gemini: 'Google',
    ollama: 'Ollama',
    custom: 'Custom',
  }
  return labelMap[raw] || raw
}

function ensureSavedModelVisible(modelId: string) {
  if (!modelId || models.value.some((item) => item.id === modelId)) {
    return
  }

  const fallbackName = modelId.includes('/') ? modelId.split('/').slice(1).join('/') : modelId
  models.value = [
    ...models.value,
    {
      id: modelId,
      name: `${fallbackName}（当前已保存）`,
      provider: inferProvider(modelId),
    },
  ]
}

function hintForBackendMismatch(status: number, detail: string): string {
  if (status === 404) {
    return '后端接口不存在，请确认已启动 MCMer backend。'
  }
  if (status === 0) {
    return '无法连接后端，请检查 backend 是否运行。'
  }
  if (detail) {
    return detail
  }
  return `请求失败 (HTTP ${status})`
}

async function fetchJsonOrThrow(url: string, init?: RequestInit) {
  const res = await fetch(url, init)
  const text = await res.text()
  let parsed: any = null
  if (text) {
    try {
      parsed = JSON.parse(text)
    } catch {
      parsed = null
    }
  }

  if (!res.ok) {
    const detail = parsed?.detail || parsed?.message || text || ''
    throw new Error(hintForBackendMismatch(res.status, String(detail)))
  }

  return parsed ?? {}
}

function showEffectiveModels(modelData: { effective_models: Record<string, StageModel> }) {
  const stages = modelData.effective_models
  activeStages.value = [
    { label: '拆题', ...stages.breakdown },
    { label: '建模', ...stages.modeling },
    { label: '审核', ...stages.review },
  ]
}

async function refreshEffectiveModels() {
  try {
    showEffectiveModels(await fetchJsonOrThrow('/api/config/models'))
  } catch {
    activeStages.value = []
    saveType.value = 'error'
    saveMsg.value = '无法刷新生效模型，请检查服务商配置或重新加载。'
  }
}

async function loadSettings() {
  const [modelData, keyData] = await Promise.all([
    fetchJsonOrThrow('/api/config/models'),
    fetchJsonOrThrow('/api/config/keys'),
  ])
  models.value = modelData.models || []
  showEffectiveModels(modelData)
  for (const { key } of modelFields) {
    form[key] = keyData[key] || ''
    ensureSavedModelVisible(form[key])
  }
  saved.value = { ...form }
  ready.value = true
}

onMounted(async () => {
  try {
    await loadSettings()
  } catch (error) {
    const message = error instanceof Error ? error.message : '加载设置失败'
    saveMsg.value = message
    saveType.value = 'error'
    console.error('加载模型设置失败:', error)
  }
})

async function saveModels() {
  if (!ready.value || saving.value || !changes.value.length) return
  saving.value = true
  saveMsg.value = ''
  const payload = Object.fromEntries(changes.value.map(({ key }) => [key, form[key]]))

  try {
    await fetchJsonOrThrow('/api/config/keys', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    })
    await loadSettings()
    saveMsg.value = '模型设置已保存。'
    saveType.value = 'success'
  } catch (error) {
    const message = error instanceof Error ? error.message : '保存失败，请重试'
    saveMsg.value = message
    saveType.value = 'error'
  } finally {
    saving.value = false
    window.setTimeout(() => {
      saveMsg.value = ''
    }, 3000)
  }
}
</script>

<style scoped>
.settings-page {
  position: relative;
  z-index: 3;
  width: 100%;
  min-width: 0;
}

.settings-shell {
  display: flex;
  flex-direction: column;
  gap: 22px;
  width: 100%;
  min-width: 0;
}

.page-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 24px;
}

summary, .choose {
  color: var(--blue);
  font-size: 14px;
  font-weight: 600;
  cursor: pointer;
}

summary { padding: 4px 0; }
details[open] summary { margin-bottom: 12px; }
.selection { display: grid; gap: 8px; font-size: 14px; overflow-wrap: anywhere; }
.selection span, .selection small { color: var(--muted); }
.choose {
  justify-self: start;
  background: white;
  border: 1px solid var(--line, #ccd8ee);
  border-radius: 9px;
  padding: 9px 12px;
}

.page-header h1,
.model-head h2 {
  margin: 0;
  font-size: 38px;
  letter-spacing: -0.05em;
}

.page-desc,
.model-note,
.model-hint {
  margin: 10px 0 0;
  color: var(--muted);
  line-height: 1.7;
}

.page-action,
.btn-primary {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  min-height: 48px;
  padding: 0 22px;
  border-radius: 14px;
  font-size: 14px;
  font-weight: 700;
  cursor: pointer;
}

.page-action {
  border: 1px solid rgba(20, 28, 45, 0.12);
  background: rgba(255, 255, 255, 0.82);
  color: var(--text);
}

.page-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 20px;
  align-items: start;
  min-width: 0;
}

.model-card {
  display: flex;
  flex-direction: column;
  gap: 22px;
  min-width: 0;
  padding: 22px 20px 20px;
  border: 1px solid rgba(20, 28, 45, 0.09);
  border-radius: 18px;
  background: rgba(255, 255, 255, 0.92);
  box-shadow: 0 14px 36px rgba(18, 31, 58, 0.06);
}

.card-head {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.model-head h2 {
  font-size: 22px;
  letter-spacing: -0.03em;
}

.model-note {
  max-width: 320px;
  margin: 0;
  font-size: 13px;
  line-height: 1.65;
}

.model-stack {
  display: grid;
  gap: 14px;
}

.effective-models {
  padding: 16px;
  border: 1px solid rgba(20, 28, 45, 0.09);
  border-radius: 14px;
  background: #fbfcfe;
}

.effective-models h3 { margin: 0; font-size: 15px; }
.effective-models dl { margin: 0; }
.effective-models dl > div {
  display: grid;
  grid-template-columns: 3em minmax(0, 1fr);
  gap: 8px;
  margin-top: 12px;
  font-size: 13px;
}
.effective-models dd { margin: 0; overflow-wrap: anywhere; }
.effective-models small { display: block; margin-top: 3px; color: var(--muted); }
.model-hint { font-size: 13px; }

.save-toast {
  padding: 12px 16px;
  border-radius: 12px;
  font-size: 14px;
  font-weight: 600;
}

.save-toast.success {
  background: rgba(22, 163, 74, 0.08);
  color: var(--success);
}

.save-toast.error {
  background: rgba(220, 38, 38, 0.08);
  color: var(--error);
}

.field-group label {
  display: block;
  margin-bottom: 8px;
  font-size: 12px;
  font-weight: 600;
  color: var(--muted);
}

.model-actions {
  display: flex;
  justify-content: stretch;
}

.btn-primary {
  border: none;
  background: linear-gradient(135deg, var(--blue), var(--blue-dark));
  color: white;
  width: 100%;
  min-height: 44px;
  border-radius: 12px;
}

.btn-primary:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.spinner {
  width: 14px;
  height: 14px;
  border: 2px solid rgba(255, 255, 255, 0.3);
  border-top-color: white;
  border-radius: 50%;
  animation: spin 0.8s linear infinite;
}

@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}

@media (max-width: 1080px) {
  .page-grid {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 720px) {
  .page-header {
    flex-direction: column;
  }

  .page-header h1 { font-size: 27px; }
  .model-head h2 { font-size: 21px; }

  .model-note {
    max-width: none;
  }

  .page-action,
  .btn-primary {
    width: 100%;
  }

  .model-card {
    padding: 20px 16px 16px;
  }

  .effective-models {
    padding: 14px;
  }
}
</style>
