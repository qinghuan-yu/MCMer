<template>
  <section class="formula-results" aria-label="公式计算结果">
    <div class="summary">
      <h3 v-if="result.selected !== null">选定 k = {{ result.selected }}</h3>
      <h3 v-else>{{ result.rank ? '拟合系数' : '固定公式已逐行代入' }}</h3>
      <div v-if="result.rank" class="coefficients">
        <span v-for="(v, key) in result.parameters" :key="key" :title="String(v)">{{ key }} = {{ display(v) }}</span>
      </div>
      <dl>
        <div v-for="(v, label) in metrics" :key="label">
          <dt>{{ label }}</dt>
          <dd :title="String(v)">{{ compact(v, 6) }}</dd>
        </div>
      </dl>
    </div>
    <div v-if="result.points.length">
      <h3>分量原时刻取值</h3>
      <p>直接代入指定的 t，不减去延迟。</p>
      <div class="scroll" tabindex="0">
        <table aria-label="分量原时刻取值">
          <thead><tr><th>t</th><th v-for="name in names" :key="name">{{ name }}</th></tr></thead>
          <tbody><tr v-for="point in result.points" :key="point.x">
            <th scope="row">{{ point.x }}</th>
            <td v-for="name in names" :key="name" :title="String(point.values[name])">{{ display(point.values[name]) }}</td>
          </tr></tbody>
        </table>
      </div>
    </div>
    <div class="chart">
      <div class="chart-head">
        <h3>原表对照 · {{ result.x.length }} 行</h3>
        <div class="switch" role="group" aria-label="曲线类型">
          <button :aria-pressed="!errors" @click="errors = false">观测与重构</button>
          <button :aria-pressed="errors" @click="errors = true">残差</button>
        </div>
      </div>
      <p v-if="errors">残差 = 观测值 − 重构值，虚线表示零。横轴按原表行序排列。</p>
      <p v-else>蓝线表示重构值，橙点表示观测值。横轴按原表行序排列。</p>
      <div class="plot">
        <div class="axis">
          <span v-for="v in ticks" :key="v" :title="String(v)">{{ compact(v, 4) }}</span>
        </div>
        <svg height="150" role="img" :aria-label="errors ? '按原行序查看残差' : '按原行序查看观测和重构'"
          @pointermove="inspect" @click="inspect">
          <line v-for="v in ticks" :key="v" x1="0" x2="100%" :y1="y(v)" :y2="y(v)" />
          <line v-if="errors" class="zero" x1="0" x2="100%" :y1="y(0)" :y2="y(0)" />
          <svg viewBox="0 0 100 150" preserveAspectRatio="none">
            <polyline :points="curve" vector-effect="non-scaling-stroke" />
          </svg>
          <g v-if="!errors">
            <circle v-for="(value, i) in result.observed" :key="i" :cx="x(i) + '%'" :cy="y(value)" :r="result.x.length > 100 ? 1.6 : 3" />
          </g>
          <line class="mark" :x1="x(index) + '%'" :x2="x(index) + '%'" y1="6" y2="144" />
          <circle class="focus" :cx="x(index) + '%'" :cy="y(plotted[index])" r="4" />
        </svg>
        <input aria-label="查看原表行" type="range" min="0" :max="result.x.length-1"
          :aria-valuetext="'原表第 ' + (index+2) + ' 行'" :value="index"
          @input="index = Number(($event.target as HTMLInputElement).value)" />
      </div>
      <div class="cursor" aria-live="polite">
        <strong>原表第 {{ index+2 }} 行</strong><span>t = {{ result.x[index] }}</span>
        <span>观测 {{ display(result.observed[index]) }}</span>
        <span>重构 {{ display(result.predicted[index]) }}</span>
        <span>残差 {{ display(result.residuals[index]) }}</span>
      </div>
    </div>
    <details>
      <summary>逐行复算 · {{ result.x.length }} 行</summary>
      <p>分量列为按延迟回推后的值。各列保留登记精度，残差为观测值减重构值。</p>
      <div class="exact">
        <span v-for="(v,label) in metrics" :key="label">{{ label }} {{ v }}</span>
        <span v-for="(v,key) in result.parameters" :key="key">{{ key }} = {{ v }}</span>
      </div>
      <div class="scroll" tabindex="0">
        <table aria-label="逐行复算">
          <thead><tr><th v-for="label in columns" :key="label">{{ label }}</th></tr></thead>
          <tbody><tr v-for="(row,i) in rows" :key="i" :class="{ active: i === index }">
            <th scope="row">{{ row[0] }}</th>
            <td v-for="(value,j) in row.slice(1)" :key="j">{{ value }}</td>
          </tr></tbody>
        </table>
      </div>
    </details>
    <details v-if="result.scores.length">
      <summary>候选误差 · {{ result.scores.length }} 组</summary>
      <div class="scroll" tabindex="0">
        <table aria-label="候选误差">
          <thead><tr><th>k</th><th>均方根误差</th><th>选择</th></tr></thead>
          <tbody><tr v-for="s in result.scores" :key="s.k" :class="{ active: s.k === result.selected }">
            <th scope="row">{{ s.k }}</th><td>{{ s.rmse }}</td><td>{{ s.k === result.selected ? '选定' : '' }}</td>
          </tr></tbody>
        </table>
      </div>
    </details>
    <div class="export">
      <button @click="download">下载逐行数据 CSV</button>
      <small>包含原表两列、重构值、残差及各分量，采纳状态另见复核记录。</small>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import type { FormulaResult } from '../modelSheet'

const props = defineProps<{ result: FormulaResult; taskId: string }>()
const names = computed(() => Object.keys(props.result.components))
const columns = computed(() => ['原表行', 't', '观测值', '重构值', '残差', ...names.value.map(name => '延迟后·' + name)])
const rows = computed(() => {
  const r = props.result
  return r.x.map((t, i) => [i+2, t, r.observed[i], r.predicted[i], r.residuals[i],
    ...names.value.map(name => r.components[name][i])])
})
const metrics = computed(() => ({
  均方根误差: props.result.metrics.rmse, 平均绝对误差: props.result.metrics.mae,
  最大绝对残差: props.result.metrics.max_abs_residual, 均值对照误差: props.result.baseline_metrics.rmse,
}))

function display(n: number, digits = 12) {
  return String(Number(n.toPrecision(digits)))
}
function compact(n: number, digits: number) {
  const rounded = Number(n.toPrecision(digits))
  return String(rounded).length > digits + 5 ? rounded.toExponential() : String(rounded)
}

const index = ref(0)
const errors = ref(false)
const plotted = computed(() => errors.value ? props.result.residuals : props.result.predicted)
const ticks = computed(() => {
  const values = errors.value ? [0, ...plotted.value] : [...plotted.value, ...props.result.observed]
  const low = Math.min(...values), high = Math.max(...values)
  return high === low ? [low] : [...new Set([low, low+(high-low)/2, high])]
})
const x = (i: number) => 100 * i / (plotted.value.length - 1)
function y(v: number) {
  const values = ticks.value
  const range = values[values.length-1] - values[0]
  return range ? 136 - 122 * ((v-values[0])/range) : 75
}
const curve = computed(() => plotted.value.map((v, i) => x(i) + ',' + y(v)).join(' '))
function inspect(event: MouseEvent) {
  const rect = (event.currentTarget as SVGElement).getBoundingClientRect()
  const pos = (event.clientX-rect.left)/rect.width
  index.value = Math.round(Math.min(1, Math.max(0, pos)) * (plotted.value.length-1))
}
function download() {
  // Headers are fixed text or names restricted by the formula grammar. Rows contain numbers only.
  const csv = [columns.value, ...rows.value].map(row => row.join(',')).join('\r\n')
  const url = URL.createObjectURL(new Blob(['\uFEFF', csv, '\r\n'], { type: 'text/csv;charset=utf-8' }))
  const link = document.createElement('a')
  link.href = url
  link.download = props.taskId + '-rows.csv'
  link.click()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}
</script>

<style scoped>
.formula-results { display: grid; grid-template-columns: minmax(0,1fr); gap: 14px; margin: 12px 0 20px; font-variant-numeric: tabular-nums; }
h3 { font-size: 15px; font-weight: 650; }
.summary { background: #edf4ff; color: #173f88; border-radius: 10px; padding: 14px 16px; }
.summary h3 { font-size: 19px; }
.coefficients, .chart-head, .cursor, .export { display: flex; flex-wrap: wrap; align-items: center; gap: 3px 16px; }
.coefficients { font-size: 16px; font-weight: 550; }
dl { display: grid; grid-template-columns: repeat(auto-fit,minmax(min(8rem,100%),1fr)); gap: 10px; border-top: 1px solid #d0e0f7; margin-top: 10px; padding-top: 10px; }
dt, p, small { color: var(--muted); font-size: 13px; }
dd { font-weight: 600; white-space: nowrap; }
.exact { display: flex; gap: 3px 12px; flex-wrap: wrap; font-size: 13px; margin: 6px 0; }
.scroll { max-height: 19rem; overflow: auto; border: 1px solid var(--line); border-radius: 8px; margin-top: 6px; }
table { width: 100%; border-collapse: collapse; white-space: nowrap; text-align: right; font-size: 13px; }
td, th { padding: 6px 12px; }
thead th { position: sticky; top: 0; background: #f2f5fa; }
tbody tr + tr { border-top: 1px solid var(--line); }
.active { background: #edf4ff; color: #153c87; }
summary, button { color: var(--blue); font-weight: 600; cursor: pointer; }
summary { padding: 6px 0; }
details { border-top: 1px solid var(--line); }
details + details { margin-top: -8px; }
button { min-height: 36px; padding: 4px 10px; background: white; border: 1px solid #cbd6e5; border-radius: 7px; }
button:hover { border-color: var(--blue); }
.chart-head { justify-content: space-between; margin-bottom: 5px; }
.switch { display: flex; gap: 6px; }
.switch button { font-size: 13px; }
.switch button[aria-pressed=true] { background: var(--blue); color: white; }
.plot { display: grid; grid-template-columns: max-content minmax(0,1fr); gap: 0 10px; margin: 6px 7px 0 0; }
.axis { display: flex; flex-direction: column-reverse; justify-content: space-between; align-items: end;
  padding-block: 5px; line-height: 18px; font-size: 12px; color: var(--muted); white-space: nowrap; }
.axis:has(:only-child) { justify-content: center; }
.plot > svg { width: 100%; display: block; cursor: crosshair; overflow: visible; }
line { stroke: #d7e0ec; }
line.zero { stroke: #768299; stroke-dasharray: 5 5; }
polyline { fill: none; stroke: var(--blue); stroke-width: 2; }
circle { fill: #c7631f; }
line.mark { stroke: #354962; }
.focus { fill: var(--blue); stroke: white; }
input { grid-column: 2; width: calc(100% + 14px); margin-inline: -7px; height: 26px; accent-color: var(--blue); }
.cursor { margin-top: 3px; font-size: 13px; }
@media (max-width: 620px) {
  .switch button, .export button, summary { min-height: 42px; }
  .summary { padding: 12px; }
}
</style>
