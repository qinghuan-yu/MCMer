<template>
  <section aria-label="科学计算结果">
    <dl class="outputs">
      <div v-for="step in selected" :key="step.name">
        <dt>{{ step.name }}</dt>
        <dd>{{ Array.isArray(step.value) ? step.value.length + ' 项序列' : step.value }}</dd>
      </div>
    </dl>
    <div class="heading">
      <strong>原始列与中间结果</strong>
      <button type="button" @click="download">下载计算明细 CSV</button>
    </div>
    <div class="scroll" tabindex="0">
      <table aria-label="科学计算明细">
        <thead>
          <tr>
            <th scope="col">序号</th>
            <th v-for="series in vectors" scope="col" :key="series.name">
              {{ series.name }}<small>{{ series.source }}</small>
            </th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="i in count" :key="i">
            <th scope="row">{{ i }}</th>
            <td v-for="series in vectors" :key="series.name">{{ series.values[i-1] ?? '—' }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <p>按各列自己的序号展示。原表第 2 行对应序号 1。差分与累积积分从首个区间开始，少一项。</p>
    <details>
      <summary>查看 {{ result.steps.length }} 步计算的输入与输出</summary>
      <ol>
        <li v-for="step in result.steps" :key="step.name">
          <code>{{ step.name }} = {{ step.expression }}</code>
          <p>使用 {{ step.inputs.join('、') }}　→　{{ Array.isArray(step.value) ? step.value.length + ' 项' : step.value }}</p>
        </li>
      </ol>
      <p>在工作区内核对 code/numpy_steps.py.txt 和 result_registry.json。下载的 CSV 包含原始列、向量和标量。</p>
    </details>
  </section>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import type { ScienceDraft, ScienceResult } from '../modelSheet'

const props = defineProps<{ taskId: string; result: ScienceResult; draft: ScienceDraft }>()
const selected = computed(() => {
  const steps = new Map(props.result.steps.map(step => [step.name, step]))
  return props.result.outputs.map(name => steps.get(name)!)
})
const vectors = computed(() => [
  ...props.draft.bindings.map(({ name, column }) => ({ name, source: column, values: props.result.columns[name] })),
  ...props.result.steps.flatMap(step => Array.isArray(step.value)
    ? [{ name: step.name, source: '计算值', values: step.value }] : []),
])
const count = computed(() => Math.max(...vectors.value.map(series => series.values.length)))

function download() {
  // Long form keeps unequal lengths and scalars distinct. Only approved identifiers
  // and numbers enter the sheet, never unrestricted headers, formulas or model text.
  const rows = [['类型', '变量', '序号', '数值']]
  const append = (kind: string, name: string, value: number | number[]) => {
    if (Array.isArray(value)) value.forEach((n, i) => rows.push([kind, name, String(i+1), String(n)]))
    else rows.push([kind, name, '', String(value)])
  }
  for (const { name } of props.draft.bindings) append('原始列', name, props.result.columns[name])
  for (const step of props.result.steps) append(props.result.outputs.includes(step.name) ? '输出' : '中间量', step.name, step.value)
  const csv = rows.map(row => row.join(',')).join('\r\n')
  const url = URL.createObjectURL(new Blob(['\uFEFF', csv, '\r\n'], { type: 'text/csv;charset=utf-8' }))
  const link = document.createElement('a')
  link.href = url
  link.download = props.taskId + '-science.csv'
  link.click()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}
</script>

<style scoped>
section { min-width: 0; margin: 16px 0; }
.outputs { display: flex; flex-wrap: wrap; gap: 12px 18px;
  background: #f1f6ff; padding: 16px; border-radius: 9px; }
.outputs > div { flex: 1 1 max-content; min-width: min(120px,100%); max-width: 100%; overflow-wrap: anywhere; }
dt { color: #415a7d; font-family: Consolas, monospace; font-size: 14px; }
dd { color: #173e7c; font-size: 20px; font-weight: 600; margin-top: 3px; letter-spacing: -.02em; font-variant-numeric: tabular-nums; }
.heading { display: flex; justify-content: space-between; gap: 6px 12px; align-items: center; flex-wrap: wrap; margin: 14px 0 8px; }
button, summary { color: var(--blue); cursor: pointer; font-size: 14px; font-weight: 550; }
button { background: transparent; border: none; min-height: 34px; }
.scroll { overflow: auto; max-height: 320px; border: 1px solid var(--line); border-radius: 8px; }
table { min-width: 100%; border-spacing: 0; font-variant-numeric: tabular-nums; font-size: 14px; text-align: right; }
td, th { white-space: nowrap; padding: 6px 14px; border-bottom: 1px solid #e7ecf2; background: white; }
th { font-weight: 550; }
thead th { position: sticky; top: 0; background: #f2f5fa; z-index: 1; }
th:first-child { position: sticky; left: 0; color: var(--muted); text-align: left; }
thead th:first-child { z-index: 2; }
small, p { color: var(--muted); display: block; font-weight: 400; font-size: 13px; }
p { margin-top: 6px; }
li { margin-top: 8px; }
ol { margin-left: 20px; }
details { margin-top: 10px; }
code { font-size: 14px; overflow-wrap: anywhere; }
@media (max-width: 480px) {
  .outputs { padding: 12px; }
  .outputs > div { min-width: min(94px,100%); }
  dd { font-size: 16px; }
  td, th { padding-inline: 9px; }
}
</style>
