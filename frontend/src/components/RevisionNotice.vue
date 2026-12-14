<template>
  <aside class="revision-notice">
    <div>
      <strong>原任务{{ status }}</strong>
      <a :href="'#task/' + encodeURIComponent(origin.task_id)">查看原建模任务 {{ origin.task_id }}</a>
    </div>
    <p>本次只修订文字，未重新验证数学结论。正文中的审核、离线说明和模型用量仅指原建模任务。</p>
    <p v-if="digest" class="digest">修订稿 SHA-256 <code>{{ digest }}</code></p>
  </aside>
</template>

<script setup lang="ts">
import { computed } from 'vue'

const props = defineProps<{ origin: { task_id: string; status: string }; digest?: string }>()
const labels: Record<string, string> = { completed: '已完成', partial: '部分完成', blocked: '已阻断' }
const status = computed(() => labels[props.origin.status] || '状态待确认')
</script>

<style scoped>
.revision-notice {
  border-left: 3px solid #14756a;
  border-radius: 4px;
  padding: 10px 14px;
  margin-block: 8px;
  background: #f1f7f6;
  color: #294340;
  font-size: 0.88rem;
  line-height: 1.6;
  overflow-wrap: anywhere;
}
div { display: flex; flex-wrap: wrap; gap: 4px 16px; }
p { margin: 4px 0 0; }
a { color: #0c5e55; text-underline-offset: 3px; }
.digest { font-size: .8rem; }
code { user-select: all; }
</style>
