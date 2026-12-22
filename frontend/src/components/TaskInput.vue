<template>
  <section class="task-form" :class="{ dragging: isDragging }" @dragover.prevent="isDragging = true"
    @dragleave.prevent="isDragging = false" @drop.prevent="handleDrop">
    <textarea data-layout-anchor="task-input-textarea" v-model="question" aria-label="输入题目"
      placeholder="在这里粘贴题目，或拖入题面文档和数据表…" :disabled="loading" />

    <ul v-if="uploadedFiles.length" class="files">
      <li v-for="(file, index) in uploadedFiles" :key="file.name">
        <span>{{ file.name }}</span>
        <small>{{ formatSize(file.size) }}</small>
        <button type="button" :disabled="loading" :aria-label="'移除 ' + file.name" @click="removeFile(index)">×</button>
      </li>
    </ul>
    <fieldset v-if="questionSources.length > 1" class="sources">
      <legend>请选择题面主原件，其余文件作为附件</legend>
      <label v-for="source in questionSources" :key="source.name">
        <input type="radio" name="primary-source" :value="source.name" :disabled="loading"
          :checked="primarySource === source.name" @change="primarySource = source.name" />
        {{ source.name }}
      </label>
    </fieldset>
    <p v-if="primarySource" class="hint">主原件为 {{ primarySource }}，输入框文字会作为补充要求。</p>
    <p v-if="fileWarning" class="hint warning" role="alert">
      {{ fileWarning }}
      <button type="button" :disabled="loading" @click="fileWarning = ''">只用现有材料</button>
    </p>
    <div class="toolbar" data-layout-anchor="task-upload-area">
      <input ref="fileInput" type="file" multiple :accept="allowedExtensions.join(',')" hidden @change="handleFileSelect" />
      <button type="button" class="attach" @click="triggerFileInput" :disabled="loading">
        <svg viewBox="0 0 24 24" fill="none" width="19" height="19" aria-hidden="true">
          <path d="M20 11 11.5 19.5a6 6 0 0 1-8.5-8.5l8.5-8.5A4 4 0 0 1 17 8L8.5 16.5a2 2 0 0 1-3-3L14 5" stroke="currentColor"
            stroke-width="1.8" stroke-linecap="round" />
        </svg>
        添加附件
      </button>
      <span class="formats">PDF、DOCX、CSV、XLSX 等</span>
      <button type="button" class="start" :disabled="!canSubmit || loading" @click="handleSubmit">
        {{ loading ? '正在保存…' : '查看方案' }}
        <span aria-hidden="true" v-if="!loading">→</span>
      </button>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
interface TaskDraftPayload {
  question: string
  files: File[]
  primarySource: string
}

const props = defineProps<{
  loading: boolean
}>()

const emit = defineEmits<{
  submit: [payload: TaskDraftPayload]
}>()

const question = ref('')
const uploadedFiles = ref<File[]>([])
const isDragging = ref(false)
const fileInput = ref<HTMLInputElement>()
const fileWarning = ref('')

const questionSourceExtensions = ['.pdf', '.docx', '.txt', '.md']
const allowedExtensions = [...questionSourceExtensions, '.csv', '.xlsx']
const primarySource = ref('')
const questionSources = computed(() => uploadedFiles.value.filter(isWritingSourceFile))
watch(questionSources, sources => {
  primarySource.value = sources.length === 1 ? sources[0].name : ''
})

const canSubmit = computed(() => {
  if (fileWarning.value) return false
  return questionSources.value.length ? !!primarySource.value : !!question.value.trim()
})

function formatSize(bytes: number): string {
  if (bytes < 1024) return bytes + ' B'
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + ' KB'
  return (bytes / (1024 * 1024)).toFixed(1) + ' MB'
}

function triggerFileInput() {
  if (!props.loading) fileInput.value?.click()
}

function handleDrop(e: DragEvent) {
  isDragging.value = false
  const files = e.dataTransfer?.files
  if (files) addFiles(Array.from(files))
}

function handleFileSelect(e: Event) {
  const input = e.target as HTMLInputElement
  if (input.files) addFiles(Array.from(input.files))
  input.value = ''
}

function addFiles(newFiles: File[]) {
  if (props.loading) return
  const skipped: string[] = []
  for (const f of newFiles) {
    const ext = '.' + (f.name.split('.').pop()?.toLowerCase() || '')
    if (!allowedExtensions.includes(ext)) {
      skipped.push(f.name + '（格式不支持）')
    } else if (f.name.includes('#')) {
      skipped.push(f.name + '（请移除文件名中的井号）')
    } else if (uploadedFiles.value.some(uf => uf.name.toLowerCase() === f.name.toLowerCase())) {
      skipped.push(f.name + '（已有同名附件，请先移除再替换）')
    } else {
      uploadedFiles.value.push(f)
    }
  }
  fileWarning.value = skipped.length ? '未添加 ' + skipped.join('、') + '。' : ''
}

function isWritingSourceFile(file: File) {
  const ext = '.' + (file.name.split('.').pop()?.toLowerCase() || '')
  return questionSourceExtensions.includes(ext)
}

function removeFile(index: number) {
  if (!props.loading) uploadedFiles.value.splice(index, 1)
}

function handleSubmit() {
  if (!canSubmit.value || props.loading) return

  emit('submit', {
    question: question.value,
    files: [...uploadedFiles.value],
    primarySource: primarySource.value,
  })
}

</script>

<style scoped>
.task-form {
  background: #fff; border-radius: 16px; border: 1px solid #d4dce9;
  box-shadow: 0 4px 16px rgba(34, 55, 89, .05), 0 1px 3px rgba(34, 55, 89, .03);
  transition: border-color .15s, box-shadow .15s;
}
.task-form:focus-within, .dragging { border-color: #7c9dda; box-shadow: 0 0 0 3px #e5edfd; }
textarea {
  width: 100%; resize: vertical; color: var(--text); line-height: 1.75; display: block;
  background: transparent; padding: 20px 24px; border: none; border-radius: 16px;
}
.task-form > textarea { min-height: 190px; outline: none; }
textarea::placeholder { color: #78869b; }
.toolbar { display: flex; gap: 10px; padding: 14px 16px; align-items: center; flex-wrap: wrap; }
button { cursor: pointer; color: inherit; border: 0; background: none; font-weight: 550; }
button:disabled { cursor: not-allowed; }
.attach, .start {
  display: inline-flex; justify-content: center; align-items: center; gap: 7px;
  color: #43516a; min-height: 42px; padding: 0 12px; font-size: 14px; border-radius: 9px;
}
.attach { border: 1px solid #d9e0eb; }
.attach:hover { color: var(--blue); background: #f8faff; }
.formats { font-size: 12px; color: var(--muted); }
.start { margin-left: auto; padding: 0 19px; gap: 12px; font-size: 15px; color: #fff; background: var(--blue); }
.start span { font-size: 18px; }
.start:disabled { background: #667eaf; }
.start:hover:not(:disabled) { background: var(--blue-dark); }
.files, .sources, .hint { display: flex; flex-wrap: wrap; gap: 8px; margin: 14px 18px 0; font-size: 13px; }
.files li { display: flex; align-items: center; gap: 8px; max-width: 100%; padding: 2px 8px 2px 12px; border-radius: 8px; background: #f1f5fb; }
.files span { min-width: 0; overflow-wrap: anywhere; }
.files small { white-space: nowrap; color: var(--muted); }
.files button { font-size: 18px; width: 28px; height: 32px; }
.sources { min-width: 0; padding: 8px; border: 1px solid var(--border); border-radius: 8px; }
.sources label, .hint { overflow-wrap: anywhere; color: #566175; }
.warning { color: #a3381b; }
.warning button { color: var(--blue); text-decoration: underline; }
@media (max-width: 560px) {
  .formats { display: none; }
  .toolbar { padding: 12px; }
  .attach, .start { gap: 5px; padding: 0 12px; font-size: 14px; }
  .task-form > textarea { min-height: 160px; padding: 16px; }
}
</style>
