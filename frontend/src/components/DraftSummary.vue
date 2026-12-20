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
.formula-summary {
  background: #f4f7fb; border-radius: 8px; line-height: 1.8; padding: 12px 14px; overflow-wrap: anywhere;
  margin-top: 8px; font-family: Consolas, 'Microsoft YaHei', monospace; color: var(--text); font-size: 14px;
}
</style>
