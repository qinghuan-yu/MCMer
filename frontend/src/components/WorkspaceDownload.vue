<template>
  <span class="workspace-download" @click.stop>
    <a :href="href" :download="filename" @click.prevent="download">
      <template v-if="loading">正在打包…</template>
      <slot v-else />
    </a>
    <small v-if="error" role="alert">{{ error }}</small>
    <small v-if="digest" role="status">请在包外保存此文件的 SHA-256 <code>{{ digest }}</code></small>
  </span>
</template>

<script setup lang="ts">
import { ref } from 'vue'

const props = defineProps<{ href: string; filename: string }>()
const loading = ref(false)
const error = ref('')
const digest = ref('')

async function download() {
  if (loading.value) return
  const { href, filename } = props
  error.value = digest.value = ''
  loading.value = true
  try {
    const response = await fetch(href)
    if (!response.ok) {
      const { detail } = await response.json().catch(() => ({}))
      const groups = detail?.missing_required_groups?.join('、')
      throw new Error(groups ? '工作区材料缺失或已变化，请重新核验 ' + groups
        : detail?.message || detail || '下载失败，请稍后重试。')
    }
    const archive = URL.createObjectURL(await response.blob())
    const link = document.createElement('a')
    link.href = archive
    link.download = filename
    link.click()
    window.setTimeout(() => URL.revokeObjectURL(archive), 30_000)
    digest.value = response.headers.get('X-Workspace-SHA256') || ''
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : '下载失败，请稍后重试。'
  } finally {
    loading.value = false
  }
}
</script>

<style scoped>
.workspace-download { display: inline-flex; flex-direction: column; gap: 6px; min-width: 0; max-width: 100%; }
.workspace-download a {
  display: inline-block;
  background: var(--blue);
  color: white;
  padding: 8px 16px;
  border-radius: 6px;
  text-align: center;
  font-size: 14px;
  text-decoration: none;
}
small { max-width: min(320px, 100%); overflow-wrap: anywhere; color: #4d5462; }
code { user-select: all; }
[role="alert"] { color: #92400e; }
</style>
