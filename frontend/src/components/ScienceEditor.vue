<template>
  <section class="science" aria-label="科学计算条件">
    <div class="heading">
      <h2>原始列与变量</h2>
      <button type="button" :disabled="disabled || draft.bindings.length >= 12" @click="add">＋ 添加变量</button>
    </div>
    <div v-for="(binding, i) in draft.bindings" :key="i" class="mapping">
      <input v-model.trim="binding.name" :aria-label="'变量名 ' + (i+1)" :disabled="disabled"
        placeholder="变量名" maxlength="40" autocapitalize="off" spellcheck="false" />
      <span aria-hidden="true">←</span>
      <select v-model="binding.column" :aria-label="'原始列 ' + (i+1)" :disabled="disabled || !table">
        <option value="">{{ table ? '选择原始列' : '待选择表格' }}</option>
        <option v-for="name in table?.columns" :key="name" :value="name">{{ name }}</option>
      </select>
      <button type="button" class="remove" :disabled="disabled || draft.bindings.length === 1"
        :aria-label="'移除变量 ' + (i+1)" @click="draft.bindings.splice(i, 1)">×</button>
    </div>
    <small>用英文字母开头，可带数字和下划线。最多绑定 12 列。</small>
    <label for="science-code">Python 数值步骤</label>
    <small>每行一次赋值，最多 20 步。可引用已绑定的列和前面的结果。</small>
    <textarea id="science-code" v-model="draft.code" rows="6" aria-label="Python 数值步骤" :disabled="disabled"
      maxlength="4000" spellcheck="false" autocapitalize="off" autocorrect="off"
      :placeholder="'power = u * i\nenergy_J = np.trapezoid(power, t)\npeak_W = np.max(power)'" />
    <label for="science-output">报告变量</label>
    <input id="science-output" aria-label="报告变量" :value="outputText" @input="setOutputs"
      :disabled="disabled" placeholder="energy_J, peak_W" spellcheck="false" autocapitalize="off" />
    <small>填赋值左边的变量名，用逗号分隔。中间结果也会保留，方便复核。</small>
    <details>
      <summary>支持哪些 NumPy 和 SciPy 函数？</summary>
      <p>支持四则运算、1 至 8 的正整数次幂、<code>np.pi</code> 和以下函数。只接受数值表达式，不可导入模块、读写文件或访问网络。</p>
      <p>逐值运算　<code>np.abs, np.sin, np.cos, np.sqrt, np.log, np.log10, np.exp, np.minimum, np.maximum</code></p>
      <p>统计量　<code>np.min, np.max, np.sum, np.mean, np.median, np.std, np.var, np.percentile(y, 90)</code>。方差和标准差采用总体口径。</p>
      <p>序列　<code>np.diff(y), np.cumsum(y), np.dot(x, y), np.linalg.norm(y), np.gradient(y, x)</code></p>
      <p>积分　<code>np.trapezoid(y, x), scipy.integrate.cumulative_trapezoid(y, x)</code></p>
      <p>坐标 x 必须严格递增。相邻差分和累积积分的结果比输入少一项。向量按位置运算，需要等长。用 <code>*</code> 乘，<code>**</code> 乘方。</p>
    </details>
  </section>
</template>

<script setup lang="ts">
import { ref, watch } from 'vue'
import type { ScienceDraft, TableSample } from '../modelSheet'

defineProps<{ disabled: boolean; table?: TableSample }>()
const draft = defineModel<ScienceDraft>({ required: true })
const outputText = ref(draft.value.outputs.join(', '))
watch(draft, next => { outputText.value = next.outputs.join(', ') })
function setOutputs(event: Event) {
  outputText.value = (event.target as HTMLInputElement).value
  draft.value.outputs = outputText.value.split(/[\s,，、]+/).filter(Boolean)
}
function add() {
  if (draft.value.bindings.length < 12) draft.value.bindings.push({ name: '', column: '' })
}
</script>

<style scoped>
.science { display: grid; grid-template-columns: minmax(0, 1fr); gap: 7px; }
.heading, .mapping { display: flex; align-items: center; gap: 10px; }
.heading { justify-content: space-between; }
h2, label { font-size: 15px; font-weight: 600; }
label { margin-top: 9px; }
button, summary { cursor: pointer; color: var(--blue); font-weight: 550; font-size: 14px; }
button { border: 0; background: transparent; min-height: 34px; }
button:disabled { opacity: .5; cursor: not-allowed; }
small, .mapping span, details p { color: var(--muted); font-size: 13px; }
input, select, textarea {
  min-width: 0; width: 100%; color: var(--text); background: white; padding: 9px 12px;
  border: 1px solid #c9d2e0; border-radius: 7px; line-height: 1.45; font-size: 15px;
}
input:focus, select:focus, textarea:focus { outline: 2px solid #99bafa; outline-offset: 1px; }
input, textarea, code { font-family: Consolas, 'Microsoft YaHei', monospace; }
.mapping input { flex: 2; }
.mapping select { flex: 3; height: 41px; }
.remove { color: var(--muted); font-size: 21px; width: 32px; }
textarea { resize: vertical; background: #f8fafd; line-height: 1.65; }
details p { margin-top: 6px; overflow-wrap: anywhere; }
code { color: var(--text); }
@media (max-width: 600px) {
  input, select, textarea { padding-inline: 8px; font-size: 16px; }
  .mapping { gap: 5px; }
}
</style>
