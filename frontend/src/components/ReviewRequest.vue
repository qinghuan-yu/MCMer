<template>
  <div class="request">
    <button v-if="!preview" type="button" class="ask" :disabled="disabled || !!operation" @click="inspect">
      {{ operation === 'preview' ? '正在核对…' : operation ? '等待 AI 返回…' : label }}
    </button>
    <section v-else class="disclosure" aria-label="外发确认">
      <strong>核对本次发送内容</strong>
      <p>{{ preview.model }} · {{ preview.destination }}</p>
      <p v-if="!preview.available" role="alert">{{ preview.reason }}</p>
      <template v-else>
        <p>以下数据连同建模指令发送。按服务商计费，本次预留 {{ count(preview.reserved_tokens) }} tokens，最多 {{ preview.reserved_cny }} 元。</p>
        <p>累计已用 {{ preview.budget.calls_total }} / {{ preview.budget.max_calls }} 次，{{ count(preview.budget.charged_tokens) }} / {{ count(preview.budget.max_tokens) }} tokens。费用上限 {{ preview.budget.max_cny }} 元，限时 {{ preview.budget.max_seconds }} 秒。</p>
        <p v-if="isExecution">此次仅授权一次工具调用。模型收到以下计算范围和工具说明，数据行留在本机。步骤不符时停止计算。</p>
        <pre tabindex="0">{{ JSON.stringify(preview.input, null, 2) }}</pre>
        <details v-if="preview.tools">
          <summary>查看工具定义与提示词</summary>
          <pre tabindex="0">{{ preview.system_prompt }}</pre>
          <pre tabindex="0">{{ JSON.stringify(preview.tools, null, 2) }}</pre>
          <p>最多输出 {{ preview.output_limit }} tokens</p>
        </details>
      </template>
      <div>
        <button type="button" @click="close" :disabled="!!operation">取消</button>
        <button v-if="preview.available" type="button" class="send" @click="send" :disabled="disabled || !!operation">
          {{ operation ? '正在请求…' : isExecution ? '确认发送并计算' : '确认发送并计费' }}
        </button>
      </div>
    </section>
    <p v-if="error" role="alert">{{ error }}</p>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import type { ModelBudget } from './ModelBudgetPanel.vue'
import type { Draft, Resolution } from '../modelSheet'

interface Preview {
  available: boolean
  reason: string
  input: unknown
  model: string
  destination: string
  reserved_tokens: number
  reserved_cny: string | null
  request_key: string
  budget: ModelBudget
  tools?: unknown[]
  system_prompt?: string
  output_limit?: number
}

const props = defineProps<{
  label: string
  taskId: string
  operationPath: '/model-sheet/plan' | '/result-review/explain' | '/model-sheet/execute'
  request: ({ feedback: string } & ({ source_digest: string; version: number } | { key: string })) |
    { source_digest: string; version: number; plan_key: string; draft: Draft; resolutions: Resolution[] }
  disabled: boolean
}>()
const emit = defineEmits<{
  inspecting: [active: boolean]
  sending: [active: boolean]
  received: [data: unknown]
  failed: [message: string, status: number]
  budget: [taskId: string, budget: ModelBudget]
}>()
const url = computed(() => '/api/tasks/' + encodeURIComponent(props.taskId))
const isExecution = computed(() => props.operationPath === '/model-sheet/execute')
const snapshot = computed(() => JSON.stringify(props.request))
const preview = ref<Preview>()
const operation = ref('')
const error = ref('')
const count = (n: number) => n.toLocaleString('en-US')
let version = 0
let active = true

function close() {
  version++
  preview.value = undefined
  error.value = ''
}
watch([snapshot, url, () => props.disabled], close)
watch(() => !!preview.value || operation.value === 'preview', value => emit('inspecting', value))
onBeforeUnmount(() => { active = false; close() })

async function post(suffix: string, body: string) {
  const response = await fetch(url.value + props.operationPath + suffix, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body,
  })
  const data = await response.json()
  const reason = typeof data.detail === 'string' ? data.detail : data.detail?.message || '请求未完成，请重新核对项目和用量。'
  return { response, data, reason }
}

async function inspect() {
  if (operation.value || props.disabled) return
  close()
  const id = version
  operation.value = 'preview'
  try {
    const { response, data, reason } = await post('/preview', snapshot.value)
    if (id !== version) return
    if (!response.ok) {
      error.value = reason
      if (response.status === 409) emit('failed', reason, response.status)
    } else preview.value = data
  } catch {
    if (id === version) error.value = '预览失败，未发送给模型。'
  } finally {
    operation.value = ''
  }
}

async function send() {
  if (operation.value || !preview.value?.available || props.disabled) return
  operation.value = 'send'
  const request = JSON.stringify({ ...props.request, request_key: preview.value.request_key, confirm: true })
  preview.value = undefined
  emit('sending', true)
  try {
    const { response, data, reason } = await post('', request)
    if (active && response.ok) emit('received', data)
    else if (active) emit('failed', reason, response.status)
  } catch {
    if (active) emit('failed', '未收到回执，请重新读取并核对用量。不会自动重试。', 0)
  } finally {
    try {
      const detail = await fetch(url.value).then(r => r.json())
      if (active && detail.model_budget) emit('budget', props.taskId, detail.model_budget)
    } catch {
      if (active) error.value = '未读取到最新用量，请刷新项目。'
    }
    operation.value = ''
    if (active) emit('sending', false)
  }
}
</script>

<style scoped>
.request { max-width: 100%; min-width: 0; }
.request:has(.disclosure), .request:has([role=alert]) { width: 100%; }
button { color: var(--blue); font-size: 14px; font-weight: 600; cursor: pointer; min-height: 38px; padding: 7px 13px;
  background: white; border: 1px solid #c8d6ed; border-radius: 8px; }
button:hover:not(:disabled) { border-color: var(--blue); }
button:disabled { cursor: not-allowed; opacity: .55; }
.send { background: var(--blue); color: white; }
.disclosure { text-align: left; font-size: 14px; padding: 15px; line-height: 1.6; background: #f2f6fc; border-radius: 10px; }
.disclosure p, [role=alert] { margin: 6px 0; overflow-wrap: anywhere; }
.disclosure summary { color: var(--blue); margin-bottom: 12px; cursor: pointer; }
.disclosure div { display: flex; flex-wrap: wrap; gap: 10px; justify-content: flex-end; }
pre { background: white; padding: 12px; border: 1px solid var(--line); border-radius: 6px; font-size: 13px;
  white-space: pre-wrap; overflow: auto; overflow-wrap: anywhere; margin: 12px 0; max-height: 15rem; }
[role=alert] { color: #a33017; }
</style>
