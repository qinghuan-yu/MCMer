<template>
  <div class="checks">
    <section v-if="pending.length" class="manual" :aria-label="readOnly ? '核对记录' : '待核对的原文'">
      <h3>{{ readOnly ? '核对记录' : '需要你核对的原文' }} · {{ pending.length }} 条</h3>
      <p v-if="!readOnly" class="guide">
        {{ instructions }}修改模型后需要重新核对。
      </p>
      <div v-for="item in pending" :key="item.id" class="clause">
        <p class="quote">{{ item.source }}</p>
        <p v-if="item.current">与原文不同，当前为 {{ item.current }}</p>
        <p v-else-if="item.expected">原文对应 {{ item.expected }}</p>
        <template v-if="readOnly">
          <p class="decision">{{ description(choices.get(item.id)) }}</p>
        </template>
        <template v-else>
          <select :aria-label="'原文 ' + item.id + ' 的处理方式'" :disabled="disabled"
            :value="value(choices.get(item.id))" @change="select(item, $event)">
            <option value="">选择处理方式</option>
            <option v-for="target in item.allowed" :key="target" :value="target">{{ target }}</option>
            <option value="exclude">本次不纳入，填写理由</option>
          </select>
          <input v-if="choices.get(item.id)?.action === 'exclude'" :disabled="disabled"
            :aria-label="'原文 ' + item.id + ' 不纳入的理由'" placeholder="为什么可以不纳入本次计算？"
            maxlength="300" :value="reason(choices.get(item.id))" @input="explain(item, $event)" />
        </template>
      </div>
    </section>
    <details v-if="mapped.length" :open="adjusted > 0" class="matched">
      <summary>原文与模型对照 · {{ mapped.length }} 条<span v-if="adjusted">，其中 {{ adjusted }} 条已调整</span></summary>
      <dl>
        <template v-for="item in mapped" :key="item.id">
          <dt>{{ item.source }}</dt>
          <dd :class="{ changed: item.status === 'adjusted' }">
            {{ labels[item.field] || '对应条件' }} · {{ item.current }}
            <span v-if="item.status === 'adjusted'">（已调整）</span>
          </dd>
        </template>
      </dl>
    </details>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import type { Resolution, SourceCheck, SourceReview } from '../modelSheet'

const props = defineProps<{
  review: SourceReview
  resolutions: Resolution[]
  disabled?: boolean
  readOnly?: boolean
  integer?: boolean
  route?: boolean
}>()
const emit = defineEmits<{ update: [values: Resolution[]] }>()
const labels: Record<string, string> = {
  variables: '非负整数', objective: '目标', constraint: '约束', x: '自变量', y: '响应变量',
  route: '有向路径', table: '数据表', fit: '拟合方法', output: '要求输出',
}
const pending = computed(() => props.review.items.filter(item => item.status === 'pending'))
const mapped = computed(() => props.review.items.filter(item => item.status !== 'pending'))
const adjusted = computed(() => mapped.value.filter(item => item.status === 'adjusted').length)
const choices = computed(() => new Map(props.resolutions.map(choice => [choice.id, choice])))
const instructions = computed(() => pending.value.some(item => item.field === 'numpy')
  ? '请逐条核对原始列、单位、计算步骤和报告变量。未纳入的要求请写明理由。'
  : pending.value.some(item => item.field === 'formula')
  ? '请逐条确认原表、分量与延迟是否符合题意。未纳入的要求请写明理由。'
  : props.route
  ? '请核对方向、端点与权重。若本次不纳入其他要求，请写明理由。'
  : props.integer
  ? '请先在上方补全式子，再为每条原文选择对应内容。若本次不纳入，请写明理由。'
  : '仅按所选两列的全部观测拟合带截距的直线。若本次不纳入其他要求，请写明理由。')

function value(choice?: Resolution) {
  return choice?.action === 'link' ? choice.target : choice?.action ?? ''
}
function reason(choice?: Resolution) {
  return choice?.action === 'exclude' ? choice.reason : ''
}
function description(choice?: Resolution) {
  if (!choice) return '需要重新核对'
  return choice.action === 'link' ? '人工关联 · ' + choice.target : '未纳入 · ' + choice.reason
}
function replace(id: number, next?: Resolution) {
  const remaining = props.resolutions.filter(c => c.id !== id)
  emit('update', next ? [...remaining, next] : remaining)
}
function select(item: SourceCheck, event: Event) {
  const target = (event.target as HTMLSelectElement).value
  const ref = { key: props.review.key, id: item.id }
  if (!target) replace(item.id)
  else if (target === 'exclude') replace(item.id, { ...ref, action: 'exclude', reason: '' })
  else replace(item.id, { ...ref, action: 'link', target })
}
function explain(item: SourceCheck, event: Event) {
  replace(item.id, { id: item.id, key: props.review.key, action: 'exclude', reason: (event.target as HTMLInputElement).value })
}
</script>

<style scoped>
.checks, .manual, .clause { display: grid; grid-template-columns: minmax(0, 1fr); gap: 10px; }
.checks { font-size: 14px; line-height: 1.6; overflow-wrap: anywhere; }
.manual { padding: 14px 16px; border-radius: 9px; background: #fff7e9; color: #663c12; gap: 6px; }
h3 { font-size: 15px; font-weight: 650; }
.guide, .decision, dd { font-size: 13px; }
.clause { margin-top: 5px; padding-top: 11px; border-top: 1px solid #ebd7bd; gap: 7px; }
.quote { white-space: pre-wrap; color: var(--text); max-height: 11em; overflow: auto; }
select, input {
  width: 100%; min-width: 0; height: 40px; padding: 6px 10px; font-size: 14px; font-family: inherit;
  color: var(--text); background: white; border: 1px solid #cfbaa0; border-radius: 7px; text-overflow: ellipsis;
}
select:focus-visible, input:focus-visible { outline: 2px solid var(--blue); outline-offset: 2px; }
summary { color: var(--blue); font-weight: 600; cursor: pointer; }
dl { margin: 8px 0 0; max-height: 18rem; overflow: auto; }
dt { padding-top: 7px; }
dd { margin: 0; padding: 2px 0 7px; color: var(--muted); }
dd:not(:last-child) { border-bottom: 1px solid var(--line); }
.changed { color: #8b450e; font-weight: 600; }
@media (max-width: 600px) {
  .manual { padding: 12px; }
  input, select { font-size: 16px; }
}
</style>
