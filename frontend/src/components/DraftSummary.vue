<template>
  <div class="formula-summary">
    <template v-if="draft.kind === 'integer'">
      <p>非负整数　{{ draft.variables.join('、') || '待补充' }}</p>
      <p>{{ draft.sense === 'maximize' ? '最大化' : draft.sense === 'minimize' ? '最小化' : '方向待选' }}　{{ draft.objective || '待补充' }}</p>
      <p v-for="(constraint, i) in draft.constraints" :key="i">{{ constraint }}</p>
    </template>
    <template v-else-if="draft.kind === 'route'">
      <p>{{ draft.filename }} {{ draft.sheet }} · {{ draft.tail }} → {{ draft.head }}</p>
      <p>{{ draft.start }} 到 {{ draft.end }}，累计{{ draft.weight }}最少（{{ draft.unit }}）。容量列为 {{ draft.capacity }}。</p>
    </template>
    <template v-else-if="draft.kind === 'numpy'">
      <p>{{ draft.filename }} {{ draft.sheet }} · 按原始行序</p>
      <p>{{ draft.bindings.map(item => item.name + ' ← ' + item.column).join('，') }}</p>
      <p class="equations">{{ draft.code }}</p>
      <p>报告变量　{{ draft.outputs.join('，') }}</p>
    </template>
    <template v-else-if="draft.kind === 'formula'">
      <p>{{ draft.filename }} {{ draft.sheet }} · t 取 {{ draft.x }}，总量对照 {{ draft.y }}</p>
      <p class="equations">{{ draft.equations }}</p>
      <p v-if="draft.grid">候选参数 k　{{ draft.grid }}</p>
      <p v-if="draft.bounds">系数边界　{{ draft.bounds }}</p>
      <p v-if="draft.points">分量原时刻取值　{{ draft.points }}</p>
    </template>
    <template v-else>
      <p>{{ draft.filename || '待选择数据' }} {{ draft.sheet }}</p>
      <p>自变量 {{ draft.x || '待选' }}，响应变量 {{ draft.y || '待选' }}。拟合带截距的直线。</p>
    </template>
  </div>
</template>

<script setup lang="ts">
import type { Draft } from '../modelSheet'

defineProps<{ draft: Draft }>()
</script>

<style scoped>
.equations { white-space: pre-wrap; }
.formula-summary {
  background: #f4f7fb; border-radius: 8px; line-height: 1.8; padding: 12px 14px; overflow-wrap: anywhere;
  margin-top: 8px; font-family: Consolas, 'Microsoft YaHei', monospace; color: var(--text); font-size: 14px;
}
</style>
