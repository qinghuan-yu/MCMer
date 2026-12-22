<template>
  <section class="settings-shell" data-layout-anchor="settings-shell" aria-labelledby="settings-title">
    <header>
      <h1 id="settings-title">AI 设置</h1>
      <p>建模与解读使用 <strong>deepseek-flash</strong>。本地计算无需配置。</p>
    </header>

    <div v-if="loadFailed" class="load-error" role="alert">
      无法读取 AI 设置，请检查后端连接。
      <button type="button" @click="load">重新加载</button>
    </div>
    <p v-else-if="!saved" role="status">正在读取设置…</p>
    <form v-else @submit.prevent="run('save')" :aria-busy="!!busy" novalidate>
      <div class="field">
        <label for="ai-base">Base URL</label>
        <input id="ai-base" v-model="base" type="url" inputmode="url" :disabled="!!busy"
          autocomplete="off" spellcheck="false" placeholder="https://api.deepseek.com" />
      </div>
      <div class="field">
        <label for="ai-key">API Key</label>
        <div class="key-field">
          <input id="ai-key" v-model="key" :type="visible ? 'text' : 'password'" :disabled="!!busy"
            :placeholder="canReuse ? '已配置，留空保留原密钥' : '请输入 API Key'"
            autocomplete="off" spellcheck="false" aria-describedby="key-note" />
          <button type="button" class="reveal" :aria-label="visible ? '隐藏密钥' : '显示密钥'"
            :disabled="!key || !!busy" @click="visible = !visible">
            <svg viewBox="0 0 24 24" width="19" height="19" fill="none" stroke="currentColor"
              stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12Z" />
              <circle cx="12" cy="12" r="3" />
              <path v-if="visible" d="M3 3l18 18" />
            </svg>
          </button>
        </div>
        <p id="key-note">{{ changed && !key ? '地址已更改，请重新填写密钥。' : '密钥保存在本机后端。测试只查询模型列表，不发送项目内容。' }}</p>
      </div>
      <div class="actions">
        <button type="button" :disabled="!ready" @click="run('test')">{{ busy === 'test' ? '测试中…' : '测试连接' }}</button>
        <button class="primary" type="submit" :disabled="!ready" @click.prevent="run('save')">
          {{ busy === 'save' ? '保存中…' : '保存设置' }}
        </button>
      </div>
      <p v-if="message" :role="failed ? 'alert' : 'status'" :class="failed ? 'error' : 'success'">{{ message }}</p>
      <p v-if="!changed && saved.needs_rate" class="warning">
        此网关尚未设置费率。可测试连接，计费请求需先在后端配置 MODEL_RATE_CNY_PER_MILLION。
      </p>
    </form>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'

interface Connection {
  base_url: string
  has_key: boolean
  needs_rate?: boolean
}

const endpoint = '/api/config/connection'
const saved = ref<Connection>()
const base = ref('')
const key = ref('')
const visible = ref(false)
const busy = ref<'' | 'test' | 'save'>('')
const loadFailed = ref(false)
const message = ref('')
const failed = ref(false)
const url = computed(() => base.value.trim().replace(/\/+$/, ''))
const changed = computed(() => url.value !== saved.value?.base_url)
const canReuse = computed(() => !changed.value && saved.value?.has_key)
const ready = computed(() => !busy.value && saved.value && url.value && (key.value.trim() || canReuse.value))

watch(url, () => { key.value = ''; visible.value = false }, { flush: 'sync' })
watch([base, key], () => { message.value = '' }, { flush: 'sync' })

function restore(data: Connection) {
  if (typeof data.base_url !== 'string' || typeof data.has_key !== 'boolean') throw new Error()
  saved.value = data
  base.value = data.base_url
  key.value = ''
  visible.value = false
}

async function load() {
  loadFailed.value = false
  try {
    const response = await fetch(endpoint, { cache: 'no-store' })
    if (!response.ok) throw new Error()
    restore(await response.json())
  } catch {
    loadFailed.value = true
  }
}

async function run(action: 'test' | 'save') {
  if (!ready.value) return
  const testing = action === 'test'
  busy.value = action
  message.value = ''
  failed.value = false
  visible.value = false
  try {
    const response = await fetch(testing ? endpoint + '/test' : endpoint, {
      method: testing ? 'POST' : 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ base_url: url.value, api_key: key.value.trim() }),
    })
    const data = await response.json()
    if (!response.ok) {
      failed.value = true
      message.value = response.status === 400 && typeof data.detail === 'string'
        ? data.detail : testing ? '测试失败，请检查服务地址和密钥。' : '保存失败，请检查本机后端。'
    } else if (testing) {
      failed.value = data.ok !== true
      message.value = data.message || '未收到有效的测试结果。'
    } else {
      restore(data)
      message.value = '设置已保存。'
    }
  } catch {
    failed.value = true
    message.value = testing ? '测试失败，请检查后端连接。' : '保存失败，请检查后端连接。'
  } finally {
    busy.value = ''
  }
}

onMounted(load)
</script>

<style scoped>
.settings-shell { width: min(100%, 600px); margin: clamp(12px, 5vh, 64px) auto 0; }
header { margin-bottom: 24px; }
h1 { font-size: clamp(26px, 3vw, 32px); letter-spacing: -.03em; font-weight: 680; }
p { font-size: 14px; line-height: 1.65; color: var(--muted); overflow-wrap: anywhere; }
header p { margin-top: 8px; font-size: 15px; }
strong { color: var(--text); font-weight: 560; }
form, .load-error {
  display: grid; gap: 22px; padding: clamp(20px, 4vw, 32px); background: white;
  border: 1px solid var(--line); border-radius: 16px; box-shadow: var(--shadow-sm);
}
.field { display: grid; gap: 8px; min-width: 0; }
label { font-weight: 600; font-size: 14px; }
input {
  width: 100%; min-width: 0; border: 1px solid #cbd4e0; border-radius: 9px;
  color: var(--text); background: white; padding: 0 13px; height: 46px; font-size: 16px;
}
input:focus { outline: 3px solid var(--blue-light); border-color: var(--blue); }
input::placeholder { color: #758195; font-size: 14px; }
.key-field { position: relative; }
.key-field input { padding-right: 48px; }
button {
  min-height: 42px; padding: 0 20px; border: 1px solid #cbd4e0; border-radius: 9px;
  background: white; color: var(--text); cursor: pointer; font-size: 14px; font-weight: 560;
}
button:hover:not(:disabled) { background: #f2f5fa; }
button:disabled { opacity: .5; cursor: not-allowed; }
.reveal { position: absolute; right: 3px; top: 3px; min-height: 40px; width: 40px; padding: 0;
  display: grid; place-items: center; border: 0; background: transparent; color: var(--muted); }
.actions { display: flex; justify-content: flex-end; gap: 12px; }
.primary { color: white; background: var(--blue); border-color: var(--blue); }
.primary:hover:not(:disabled) { background: var(--blue-dark); }
.error, .load-error { color: #a33129; }
.success { color: #167044; }
.warning { color: #88520b; }
@media (max-width: 520px) {
  .settings-shell { width: 96%; }
  .actions button { flex: 1; padding: 0 8px; min-height: 46px; }
}
</style>
