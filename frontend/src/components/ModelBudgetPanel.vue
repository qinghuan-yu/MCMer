<template>
  <section class="budget" aria-label="模型调用与费用">
    <template v-if="status === 'pending'">
      <strong>{{ budget.models.join('、') }}</strong>
      <p>本次上限　{{ budget.max_calls }} 次请求 · {{ count(budget.max_tokens) }} tokens · {{ budget.max_seconds }} 秒 · {{ budget.max_cny }} 元</p>
      <p v-if="budget.rate_cny_per_million">按每百万 tokens {{ budget.rate_cny_per_million }} 元预留，实际费用以服务商账单为准。</p>
      <p v-else role="alert">无法确定费率。请先在后端设置 MODEL_RATE_CNY_PER_MILLION，再重新提交。</p>
    </template>
    <template v-else>
      <p>模型请求 {{ budget.calls_total }}/{{ budget.max_calls }} 次 · 服务商回执 {{ count(budget.known_tokens) }} tokens
        <span v-if="budget.conservative_cny != null"> · {{ budget.unsettled ? '含预留' : '保守估算' }} {{ budget.conservative_cny }} 元 / 上限 {{ budget.max_cny }} 元</span>
      </p>
      <p v-if="budget.reconciliation">用户补记第 {{ budget.reconciliation.number }} 次请求 {{ count(budget.reconciliation.total_tokens) }} tokens，合计 {{ count(budget.charged_tokens) }} tokens。已核对，保留原失败或取消记录。</p>
      <template v-else-if="budget.unsettled">
        <div v-if="status === 'failed' || status === 'cancelled' || status === 'completed'" class="review">
          <strong>第 {{ budget.unsettled.number }} 次请求用量未知</strong>
          <p>{{ budget.unsettled.model }} · {{ new Date(budget.unsettled.started_at).toLocaleString('zh-CN') }} · 预留 {{ count(budget.unsettled.reserved_tokens) }} tokens</p>
          <p>请查阅服务商账单，填写这一次的总用量。只能补记一次，不会启动任务。</p>
          <div class="controls">
            <input v-model="tokens" aria-label="账单中的本次总 tokens" inputmode="numeric"
              placeholder="本次总 tokens" :disabled="saving" />
            <button type="button" :disabled="saving || !valid" @click="reconcile">确认补记</button>
          </div>
          <p v-if="error" role="alert">{{ error }}</p>
        </div>
        <p v-else>等待用量回执，已预留 {{ count(budget.unsettled.reserved_tokens) }} tokens。</p>
      </template>
    </template>
  </section>
</template>

<script lang="ts">
export interface ModelBudget {
  models: string[]
  max_calls: number
  max_tokens: number
  max_seconds: number
  max_cny: string
  rate_cny_per_million: string | null
  calls_total: number
  known_tokens: number
  charged_tokens: number
  conservative_cny: string | null
  unsettled?: { number: number; model: string; started_at: string; reserved_tokens: number } | null
  reconciliation?: { number: number; total_tokens: number }
}
</script>

<script setup lang="ts">
import { computed, ref } from 'vue'

const props = defineProps<{ taskId: string; status: string; budget: ModelBudget }>()
const emit = defineEmits<{ reconciled: [taskId: string, budget: ModelBudget] }>()
const count = (n: number) => n.toLocaleString('en-US')
const tokens = ref('')
const saving = ref(false)
const error = ref('')
const valid = computed(() => /^(0|[1-9]\d*)$/.test(tokens.value.trim()) && Number.isSafeInteger(Number(tokens.value)))

async function reconcile() {
  const { taskId, budget: { unsettled } } = props
  if (saving.value || !valid.value || !unsettled) return
  const total = Number(tokens.value)
  if (!window.confirm(`确认第 ${unsettled.number} 次请求的用量为 ${count(total)} tokens？保存后无法再次补记。`)) return
  saving.value = true
  error.value = ''
  try {
    const response = await fetch('/api/tasks/' + encodeURIComponent(taskId) + '/usage/reconcile', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ number: unsettled.number, total_tokens: total }),
    })
    const data = await response.json()
    if (!response.ok || data.task_id !== taskId || !data.model_budget?.reconciliation) {
      throw new Error(typeof data.detail === 'string' ? data.detail : '请重新打开原项目，确认账单记录。')
    }
    emit('reconciled', taskId, data.model_budget)
  } catch (e) {
    error.value = e instanceof Error ? e.message : '请重新打开原项目，确认账单记录。'
  } finally {
    saving.value = false
  }
}
</script>

<style scoped>
.budget {
  max-width: 100%;
  padding: 10px 14px;
  background: #f2f6fd;
  color: #364b6c;
  border-radius: 8px;
  line-height: 1.6;
  font-size: 13px;
  text-align: left;
  font-variant-numeric: tabular-nums;
  overflow-wrap: anywhere;
}
.budget strong { color: #182e54; }
.budget [role="alert"] { color: #a83222; }
.review { margin-top: 6px; }
.controls { display: flex; gap: 8px; flex-wrap: wrap; margin: 8px 0; }
.controls :is(input, button) { font: inherit; padding: 7px 12px; max-width: 100%; border-radius: 6px; border: 1px solid #c7d6ed; }
.controls button { background: var(--blue); color: white; cursor: pointer; }
.controls button:disabled { opacity: .55; cursor: not-allowed; }
</style>
