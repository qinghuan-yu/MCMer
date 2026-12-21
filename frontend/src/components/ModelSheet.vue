<template>
  <div class="review">
    <div class="heading">
      <h1>{{ state?.plan ? '审核建模方案' : '核对模型' }}</h1>
      <span v-if="state" role="status">{{ savedLabel }}</span>
    </div>
    <p v-if="!state && !error" class="loading">正在读取本地材料…</p>
    <template v-if="state && draft">
      <details class="original" open>
        <summary>原题与要求</summary>
        <p tabindex="0">{{ state.question }}</p>
      </details>
      <section v-if="state.plan" class="plan">
        <div class="group-head">
          <h2>{{ edited ? '保存时的题意理解' : '题意理解' }}</h2>
          <template v-if="!state.locked && !isRecipe">
            <button class="link" :disabled="disabled" @click="openRecipe('numpy')">填写计算步骤</button>
            <button class="link shortcut" :disabled="disabled" @click="openRecipe('formula')">填写公式</button>
          </template>
          <span>{{ state.plan.origin === 'ai' ? 'AI 提议 · 请核对' : budget?.calls_total ? '本地整理' : '本地草案 · 未调用 AI' }}</span>
        </div>
        <p>{{ state.plan.understanding }}</p>
        <h2>建议方法</h2>
        <p>{{ state.plan.method }}</p>
        <div class="scope">
          <strong>{{ edited ? '上次保存的范围' : '本次计算范围' }}</strong>
          <p>{{ state.plan.scope }}</p>
        </div>
        <aside v-if="!edited && (state.plan.questions.length || state.plan.reason)" class="unresolved">
          <strong>{{ state.plan.reason }}</strong>
          <p v-for="q in state.plan.questions" :key="q">{{ q }}</p>
          <p v-if="keptFormula">保留了上次的公式。可在下方修改，或按原公式更新本地方案后重新核对。</p>
          <p v-if="keptScience">保留了上次的计算步骤。更新本地方案后请重新核对。</p>
        </aside>
        <details>
          <summary>假设、备选方法与核验步骤</summary>
          <template v-if="state.plan.assumptions.length">
            <h3>假设</h3>
            <ul><li v-for="item in state.plan.assumptions" :key="item">{{ item }}</li></ul>
          </template>
          <h3>方法取舍</h3>
          <ul><li v-for="item in state.plan.approaches" :key="item">{{ item }}</li></ul>
          <h3>计算与核验</h3>
          <ol><li v-for="(item, index) in [...state.plan.steps, ...state.plan.checks]" :key="index">{{ item }}</li></ol>
        </details>
        <p v-if="state.plan.feedback" class="note">已提交的修改意见　{{ state.plan.feedback }}</p>
        <p v-if="state.return_feedback && state.return_feedback !== state.plan.feedback" class="note">上版退回意见　{{ state.return_feedback }}</p>
        <details v-if="!state.locked" class="refine"
          :open="!isRecipe || !!state.return_feedback || state.ai.status === 'running'">
          <summary>修改意见与 AI 辅助</summary>
          <button v-if="isRecipe && state.return_feedback && !feedback.trim()"
            class="link" :disabled="disabled" @click="feedback = state.return_feedback">将退回意见填入修改框</button>
          <textarea aria-label="方案修改意见" v-model="feedback" maxlength="1500" :disabled="disabled" rows="2"
            :placeholder="draft.kind === 'route' ? '有修改意见？例如「改按距离，单位为公里」或「从 A 到 C」' : '补充对题目的理解、假设或想比较的方法…'" />
          <div class="refine-actions">
            <small v-if="operation === 'plan' || state.ai.status === 'running'">
              正在生成方案　<button class="link" @click="stopSuggestion">停止请求</button>
            </small>
            <small v-else-if="keptFormula">当前 AI 方案只含讨论。要让 AI 看到保留的公式，请先用它更新本地方案。</small>
            <small v-else-if="keptScience">请先用保留的步骤更新方案，再交给 AI 修改。</small>
            <small v-else-if="draft.kind === 'numpy'">可在本机执行。请 AI 修改前会预览已保存的列名和计算步骤。</small>
            <small v-else-if="draft.kind === 'formula'">可直接在本机计算。请 AI 修改时会预览已保存的公式。</small>
            <small v-else>可多次修改。使用 AI 前先预览费用和材料。</small>
            <button v-if="draft.kind === 'route' && feedback.trim()" class="secondary" :disabled="disabled || dirty"
              @click="applyFeedback">本地修改</button>
            <ReviewRequest label="请 AI 拟方案" :task-id="taskId" operation-path="/model-sheet/plan"
              :disabled="disabled || dirty || authorizing" :request="{ feedback, source_digest: state.source_digest, version: state.version }"
              @inspecting="inspecting = $event" @sending="operation = $event ? 'plan' : ''"
              @received="receivePlan" @failed="requestFailed"
              @budget="(id, next) => emit('budget', id, next)" />
          </div>
        </details>
      </section>
      <details ref="editor" class="editor" aria-label="计算条件" :open="showEditor">
        <summary v-if="state.plan">{{ state.plan.draft ? '查看或修改计算条件' : '手动选择已支持的计算方法' }}
          <small v-if="missing">还需核对 {{ missing }} 条原文</small>
        </summary>
        <div class="mode" role="group" aria-label="模型类型">
          <button :aria-pressed="draft.kind === 'numpy'" :disabled="disabled" @click="selectKind('numpy')">科学计算</button>
          <button :aria-pressed="draft.kind === 'formula'" :disabled="disabled" @click="selectKind('formula')">按公式计算</button>
          <button :aria-pressed="draft.kind === 'integer'" :disabled="disabled" @click="selectKind('integer')">整数规划</button>
          <button :aria-pressed="draft.kind === 'regression'" :disabled="disabled" @click="selectKind('regression')">一元回归</button>
          <button :aria-pressed="draft.kind === 'route'" :disabled="disabled" @click="selectKind('route')">有向最短路</button>
        </div>
        <div class="body">
          <aside v-if="comparison?.hint" class="unresolved" role="note">{{ comparison.hint }}</aside>
          <template v-if="draft.kind === 'integer'">
            <div class="group">
              <label for="variables">决策变量 <small>均为非负整数，用逗号分隔</small></label>
              <input id="variables" :value="names" @input="setNames" placeholder="x, y" :disabled="disabled" spellcheck="false" />
            </div>
            <div class="group">
              <label for="objective">目标函数</label>
              <div class="row">
                <select aria-label="优化方向" v-model="draft.sense" :disabled="disabled">
                  <option value="">选择方向</option>
                  <option value="maximize">最大化</option>
                  <option value="minimize">最小化</option>
                </select>
                <input id="objective" v-model="draft.objective" :disabled="disabled" placeholder="例如 2x + 3y"
                  maxlength="600" spellcheck="false" />
              </div>
            </div>
            <div class="group">
              <div class="group-head">
                <h2>约束条件</h2>
                <button v-if="!state.locked" class="link" @click="addRow" :disabled="disabled || draft.constraints.length >= 50">＋ 添加约束</button>
              </div>
              <div v-if="!draft.constraints.length" class="empty">请添加约束，为每个变量给出有限范围。</div>
              <div v-for="(_, index) in draft.constraints" :key="index" class="row constraint">
                <input :aria-label="'约束 ' + (index + 1)" v-model="draft.constraints[index]" :disabled="disabled"
                  placeholder="例如 x + 2y <= 8" spellcheck="false" maxlength="600" />
                <button v-if="!state.locked" class="remove" :disabled="disabled" @click="removeRow(index)"
                  :aria-label="'删除约束 ' + (index + 1)">×</button>
              </div>
              <small>可用 ≤、≥、= 或 &lt;=、&gt;=。仅支持线性式，候选点最多 10 万个。</small>
            </div>
          </template>
          <template v-else-if="state.tables.length">
            <div class="group">
              <label for="source-table">数据表</label>
              <select id="source-table" :value="tableIndex" :disabled="disabled" @change="selectTable">
                <option value="-1">请选择表格</option>
                <option v-for="(item, i) in state.tables" :value="i" :key="i">
                  {{ item.filename }} {{ item.sheet && ' / ' + item.sheet }} · {{ item.count }} 行
                </option>
              </select>
            </div>
            <template v-if="table">
              <div v-if="draft.kind === 'route'" class="route-fields">
                <label class="group" v-for="(label, key) in routeColumns" :key="key">{{ label }}
                  <select :aria-label="label" v-model="draft[key]" :disabled="disabled">
                    <option value="">选择列</option>
                    <option v-for="name in table.columns" :key="name" :value="name">{{ name }}</option>
                  </select>
                </label>
                <label class="group">起点节点<input v-model.trim="draft.start" aria-label="起点节点" :disabled="disabled" /></label>
                <label class="group">终点节点<input v-model.trim="draft.end" aria-label="终点节点" :disabled="disabled" /></label>
                <label class="group">权重单位<input v-model.trim="draft.unit" aria-label="权重单位" :disabled="disabled" /></label>
              </div>
              <div v-else-if="draft.kind !== 'numpy'" class="column-choice">
                <label class="group">自变量 {{ draft.kind === 'formula' ? 't' : 'x' }}
                  <select v-model="draft.x" :disabled="disabled" aria-label="自变量">
                    <option value="">请选择列</option>
                    <option v-for="name in table.columns" :key="name" :value="name">{{ name }}</option>
                  </select>
                </label>
                <button class="swap" :disabled="disabled" @click="swap">⇄ 交换</button>
                <label class="group">{{ draft.kind === 'formula' ? '观测总量 y' : '响应变量 y' }}
                  <select v-model="draft.y" :disabled="disabled" aria-label="响应变量">
                    <option value="">请选择列</option>
                    <option v-for="name in table.columns" :key="name" :value="name">{{ name }}</option>
                  </select>
                </label>
              </div>
              <div class="group">
                <details :open="!isRecipe">
                  <summary>数据预览 <small>前 {{ table.preview.length }} 行，共 {{ table.count }} 行</small></summary>
                  <div class="preview" tabindex="0">
                    <table>
                      <thead><tr><th v-for="name in table.columns" :key="name">{{ name }}</th></tr></thead>
                      <tbody>
                        <tr v-for="(row, i) in table.preview" :key="i">
                          <td v-for="(cell, j) in row" :key="j">{{ cell }}</td>
                        </tr>
                      </tbody>
                    </table>
                  </div>
                </details>
                <small v-if="draft.kind === 'route'">每行一条有向边。容量供流量核验，选路只按权重累加。</small>
                <small v-else-if="draft.kind === 'numpy'">按原始顺序使用全表。请核对数值、单位和缺失项。</small>
                <small v-else-if="draft.kind === 'formula'">使用两列的全部数值行。各分量按延迟相加，与原表总量比较。</small>
                <small v-else>按所选两列的全部观测，用普通最小二乘法拟合带截距直线。数据须为完整数值。</small>
              </div>
            </template>
          </template>
          <div v-else class="empty">
            <h2>没有可选的数据表</h2>
            <p v-if="draft.kind === 'route'">添加 CSV 或 XLSX，包含起点、终点、非负权重、容量。支持 2 至 200 条有向边。</p>
            <p v-else-if="draft.kind === 'numpy'">添加 CSV 或 XLSX。首行为列名，至少一列，支持 2 至 1,000 行观测。</p>
            <p v-else>请上传 CSV 或 XLSX。首行为列名，至少两列，包含 2 至 1,000 对观测。</p>
            <label class="add-data" v-if="!state.locked">
              <input type="file" accept=".csv,.xlsx" :disabled="disabled" @change="addTable" aria-label="添加数据表" />
            </label>
          </div>
          <template v-if="draft.kind === 'numpy'">
            <ScienceEditor v-model="draft" :table="table" :disabled="disabled" />
            <aside v-if="sciencePreview" :class="sciencePreview.ready ? 'scope' : 'unresolved'" role="status">
              <strong>{{ sciencePreview.ready ? '待保存的计算范围' : '请修改计算条件' }}</strong>
              <p class="equations">{{ sciencePreview.reason || sciencePreview.scope }}</p>
              <small v-if="sciencePreview.ready">已检查列与步骤，尚未执行。保存后可逐条核对原文。</small>
            </aside>
          </template>
          <template v-if="draft.kind === 'formula'">
            <label class="group">分量公式
              <small>每行一个分量，未知系数用英文字母表示。用 * 写乘号。</small>
              <textarea aria-label="分量公式" class="equations" v-model="draft.equations" rows="4"
                maxlength="3200" spellcheck="false" :disabled="disabled"
                :placeholder="'底值@1 = 2+0.5*t\n趋势 = a+b*t+c*max(t-k,0)'" />
            </label>
            <div class="options">
              <label class="group">候选参数 k
                <input aria-label="候选参数 k" :disabled="disabled" spellcheck="false" v-model="draft.grid"
                  maxlength="1000" placeholder="1:8 或 0.2,0.4" />
              </label>
              <label class="group">系数边界
                <input aria-label="系数边界" :disabled="disabled" spellcheck="false" v-model="draft.bounds"
                  maxlength="1000" placeholder="b>=0,c<=0" />
              </label>
              <label class="group">取值点
                <input aria-label="取值点" :disabled="disabled" spellcheck="false" v-model="draft.points"
                  maxlength="400" placeholder="2,5" />
              </label>
            </div>
            <div class="help">
              <p>后三项按需填写。分量名后加 @1 表示延迟一个 t 单位，汇总时用 t−1，取值点按分量自身时刻计算。</p>
              <details>
                <summary>公式写法与计算限制</summary>
                <p>固定式直接代入，例如 <code>底值 = 2+0.5*t</code>。未知系数须线性出现，例如 <code>响应 = a*exp(-k*t)+b</code>，同名系数会共享。不能把两个未知系数相乘或互相引用分量。</p>
                <p>可用四则运算、已知量的 0 至 8 次整数幂、pi、abs、min、max、sin、cos、exp、log、sqrt。函数内只用 t、k 和已知常数。</p>
                <p><code>window(t,起点,终点)</code> 在左闭右开区间内为 1。<code>pulse(t,起点,宽度,周期)</code> 将窗口周期重复。延迟也会作用于首行，请核对起始时刻前的公式是否成立。</p>
                <p>最多 16 个分量、32 个待估系数、24 个取值点。k 只能从给定的至多 120 个候选中选择，1:8 包含两端。边界按系数分别指定，例如 <code>0&lt;=a&lt;=2</code>。不支持外推或任意脚本。</p>
              </details>
            </div>
            <aside v-if="formulaPreview" :class="formulaPreview.ready ? 'scope' : 'unresolved'" role="status">
              <strong>{{ formulaPreview.ready ? '待保存的计算范围' : '请修改计算条件' }}</strong>
              <p class="equations">{{ formulaPreview.reason || formulaPreview.scope }}</p>
              <small v-if="formulaPreview.ready">只检查了输入。确认计算时再检验参数能否唯一确定。</small>
            </aside>
          </template>
          <div class="boundary">
            <p>{{ changeNote }}请核对是否遗漏条件。结果只适用于你确认的模型。</p>
            <button v-if="!state.locked && edited && state.draft.kind === 'formula'" class="link"
              :disabled="disabled" @click="resetDraft(state.draft)">恢复已保存的公式</button>
            <button v-else-if="!state.locked && edited && state.draft.kind === 'numpy'" class="link"
              :disabled="disabled" @click="resetDraft(state.draft)">恢复已保存的步骤</button>
            <button v-else-if="!state.locked && !isRecipe && changed && state.origin === 'local'"
              class="link" :disabled="disabled" @click="adopt">恢复本地建议</button>
          </div>
        </div>
      </details>

      <p v-if="checking" class="required" role="status">正在重新核对原文…</p>
      <p v-else-if="previewError" role="alert">
        {{ previewError }} <button v-if="!stale" class="link" :disabled="busy" @click="scheduleReview">重新核对</button>
      </p>
      <SourceChecks v-else-if="comparison?.items.length" class="source-review" :review="comparison" :resolutions="resolutions"
        :integer="draft.kind === 'integer'" :route="draft.kind === 'route'" :read-only="state.locked" :disabled="disabled" @update="resolutions = $event" />
      <aside v-else-if="!comparison && state.review_notes?.length" class="unresolved" role="note">
        <h2>本地规则未能核对以下要求</h2>
        <ul tabindex="0"><li v-for="note in state.review_notes" :key="note">{{ note }}</li></ul>
        <p>请对照原题检查。没有写进模型的条件不会参与计算。</p>
      </aside>
      <details v-if="!state.plan && !state.locked" class="ai" :open="state.ai.status === 'running' || state.origin === 'ai'">
        <summary>AI 辅助填写 <small>可选 · 最多 1 次</small></summary>
        <template v-if="state.ai.status === 'running' || operation === 'suggest'">
          <p role="status">正在生成建议，请勿重复提交。停止后可能需要核对已发生的用量。</p>
          <button class="link" @click="stopSuggestion">停止建议</button>
        </template>
        <template v-else-if="state.origin === 'ai'">
          <DraftSummary :draft="state.suggestion" />
          <p>AI 只提供建议，请对照原题自行判断。</p>
          <button v-if="changed" class="secondary" :disabled="disabled" @click="adopt">采用建议</button>
        </template>
        <p v-else-if="state.ai.status === 'invalid'">返回格式不符合要求，已保留草稿。你可以继续手动填写，不会自动重试。</p>
        <template v-else-if="state.ai.available">
          <p>仅发送题面及补充文字、候选表的文件名、工作表名、列名和行数。表格预览、手填草稿和项目历史不随请求发送。</p>
          <p>{{ state.ai.model }} · {{ state.ai.destination }}</p>
          <p>按服务商计费。本次预留 {{ state.ai.reserved_tokens.toLocaleString() }} tokens，按最高单价估算 {{ state.ai.reserved_cny }} 元。</p>
          <p v-if="budget">任务上限为 {{ budget.max_cny }} 元、{{ budget.max_tokens.toLocaleString() }} tokens 和 {{ budget.max_seconds }} 秒。</p>
          <button class="secondary" :disabled="disabled" @click="requestSuggestion">确认发送并获取建议</button>
        </template>
        <p v-else>{{ state.ai.reason }}</p>
        <button v-if="state.ai.status === 'unused' && !state.ai.available" class="link" @click="load" :disabled="disabled || dirty">刷新配置</button>
      </details>
      <ModelBudgetPanel v-if="budget?.calls_total" :budget="budget" :task-id="taskId" status="review" />
      <p v-if="state.locked && !state.confirmed" role="alert">原件或条件有变化，确认已失效。请返回编辑并重新核对。</p>
      <p v-else-if="state.confirmed && state.agent_execution" class="unresolved">本版已授权一次模型工具调用，启动后将发送已确认范围并计费。返回编辑可撤回授权。</p>
    </template>
    <p v-if="error || pendingError" role="alert">{{ error || pendingError }}</p>
    <p v-else-if="state?.plan && edited" class="required" role="status">条件已改动。保存草稿后，请重新核对方案与计算范围。</p>
    <p v-else-if="feedback.trim()" class="required" role="status">修改意见尚未应用。请先更新方案，或清空意见沿用原方案。</p>
    <p v-else-if="requiredInput && !disabled && (!state?.plan || state.plan.draft)" class="required" role="status">{{ requiredInput }}</p>
    <p v-else-if="missing && !disabled && !checking && (!state?.plan || state.plan.draft)" class="required" role="status">还有 {{ missing }} 条原文需要核对。</p>
    <div class="actions">
      <button class="link" @click="$emit('back')" :disabled="busy">返回项目</button>
      <button v-if="!state || stale" @click="load" class="secondary" :disabled="busy">重新读取</button>
      <template v-else-if="draft">
        <button v-if="state.locked" class="secondary" :disabled="busy" @click="unlock">返回编辑</button>
        <button v-else-if="keptFormula && !edited" class="secondary" :disabled="disabled" @click="save">按保留的公式更新方案</button>
        <button v-else-if="keptScience && !edited" class="secondary" :disabled="disabled" @click="save">按保留的步骤更新方案</button>
        <button v-else-if="dirty || !state.plan" class="secondary" :disabled="disabled || !dirty" @click="save">保存草稿</button>
        <ReviewRequest v-if="state.plan && !state.locked" label="让 AI 调用工具" :task-id="taskId"
          operation-path="/model-sheet/execute" :disabled="busy || !canStart"
          :request="{ source_digest: state.source_digest, version: state.version, plan_key: state.plan.key, draft, resolutions }"
          @inspecting="authorizing = $event" @sending="operation = $event ? 'execute' : ''"
          @received="receiveAuthorization" @failed="requestFailed" @budget="(id, next) => emit('budget', id, next)" />
        <button class="primary" :disabled="busy || !canStart || authorizing" @click="confirm">
          {{ state.confirmed ? state.agent_execution ? '启动已授权的工具调用' : '开始计算' : state.plan ? '确认并计算 · 本地' : '确认并计算' }}
        </button>
      </template>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onMounted, onBeforeUnmount, ref, watch } from 'vue'
import type { Draft, Resolution, SheetState, SourceReview, TableSample } from '../modelSheet'
import DraftSummary from './DraftSummary.vue'
import ModelBudgetPanel, { type ModelBudget } from './ModelBudgetPanel.vue'
import SourceChecks from './SourceChecks.vue'
import ReviewRequest from './ReviewRequest.vue'
import ScienceEditor from './ScienceEditor.vue'

const props = defineProps<{ taskId: string; pendingError: string; budget: ModelBudget | null }>()
const emit = defineEmits<{
  start: [taskId: string]
  refresh: [taskId: string]
  dirty: [modified: boolean]
  back: []
  budget: [taskId: string, next: ModelBudget]
}>()
const url = '/api/tasks/' + encodeURIComponent(props.taskId)
const state = ref<SheetState>()
const draft = ref<Draft>()
const editor = ref<HTMLDetailsElement>()
const comparison = ref<SourceReview>()
const resolutions = ref<Resolution[]>([])
const checking = ref(false)
const previewError = ref('')
const missing = computed(() => comparison.value?.items.filter(item => item.status === 'pending' &&
  !resolutions.value.some(r => r.id === item.id && r.key === comparison.value?.key &&
    (r.action === 'link' ? item.allowed.includes(r.target) : !!r.reason.trim()))).length ?? 0)
const names = ref('')
const error = ref('')
const stale = ref(false)
const operation = ref('')
const feedback = ref('')
const inspecting = ref(false)
const authorizing = ref(false)
const routeColumns = { tail: '起点列', head: '终点列', weight: '权重列', capacity: '容量列' } as const
const busy = computed(() => !!operation.value || state.value?.ai.status === 'running')
const disabled = computed(() => busy.value || !!state.value?.locked || stale.value)
const changed = computed(() => JSON.stringify(draft.value) !== JSON.stringify(state.value?.suggestion))
const edited = computed(() => !!state.value && JSON.stringify(draft.value) !== JSON.stringify(state.value.draft))
const formulaPreview = computed(() => edited.value ? comparison.value?.formula_preview : undefined)
const sciencePreview = computed(() => edited.value ? comparison.value?.science_preview : undefined)
const isRecipe = computed(() => draft.value?.kind === 'formula' || draft.value?.kind === 'numpy')
const keptScience = computed(() => state.value?.plan?.draft === null && state.value.draft.kind === 'numpy')
const keptFormula = computed(() => state.value?.plan?.draft === null && state.value.draft.kind === 'formula')
const dirty = computed(() => edited.value || JSON.stringify(resolutions.value) !== JSON.stringify(state.value?.resolutions ?? []))
const unsaved = computed(() => dirty.value || !!feedback.value.trim())
const savedLabel = computed(() => {
  if (operation.value) return operation.value === 'suggest' ? '正在请求建议' : '正在处理…'
  if (state.value?.confirmed) return '已确认，尚未启动'
  if (stale.value) return '版本已改变'
  return unsaved.value ? '草稿未保存' : '项目已保存'
})
const changeNote = computed(() => draft.value?.kind === 'numpy' && changed.value ? '按手填步骤计算。' :
  draft.value?.kind === 'formula' && changed.value ? '按手填公式计算。' :
  changed.value ? '模型与初始建议不同。' :
  state.value?.origin === 'ai' ? '内容来自 AI 建议。' : '内容由本地规则提取。')
const tableIndex = computed(() => {
  const current = draft.value
  if (!state.value || !current || current.kind === 'integer') return -1
  return state.value.tables.findIndex(t => current.filename === t.filename && current.sheet === t.sheet)
})
const table = computed(() => state.value?.tables[tableIndex.value])
const requiredInput = computed(() => {
  const item = draft.value
  if (!item) return ''
  if (item.kind === 'numpy') {
    if (!table.value) return state.value?.tables.length ? '请选择数据表。' : '请先添加数据表。'
    if (!item.bindings.length || item.bindings.some(row => !row.name || !table.value?.columns.includes(row.column))) {
      return '请将每个变量对应到原始列。'
    }
    if (!item.code.trim() || !item.outputs.length) return '请填写数值步骤和报告变量。'
    return ''
  }
  if (item.kind === 'route') {
    if (!table.value) return '请选择路网数据表。'
    const columns = [item.tail, item.head, item.weight, item.capacity]
    if (columns.some(x => !table.value?.columns.includes(x)) || new Set(columns).size !== columns.length) {
      return '请选择不同的起点、终点、权重和容量列。'
    }
    if (!item.start || !item.end || item.start === item.end || !item.unit) return '请指定不同的起点、终点和权重单位。'
    return ''
  }
  if (item.kind === 'regression' || item.kind === 'formula') {
    if (!table.value) return state.value?.tables.length ? '请选择数据表。' : '请先添加数据表。'
    if (!table.value.columns.includes(item.x) || !table.value.columns.includes(item.y)) return '请选择自变量和响应变量。'
    if (item.x === item.y) return '请选择两个不同的列。'
    if (item.kind === 'formula' && !item.equations.trim()) return '请填写至少一个分量公式。'
    return ''
  }
  if (!item.variables.length) return '请填写决策变量。'
  if (!item.sense) return '请选择最大化或最小化。'
  if (!item.objective.trim()) return '请填写目标函数。'
  if (!item.constraints.length) return '请至少添加一条约束。'
  if (item.constraints.some(row => !row.trim())) return '请填写或删除空白约束。'
  return ''
})
// Opening the editor must not depend on text entry. Otherwise the first keystroke can hide the focused input.
const showEditor = computed(() => {
  const plan = state.value?.plan
  return !plan || edited.value || keptFormula.value || keptScience.value || !!plan.draft && (!plan.ready || !!requiredInput.value ||
    (plan.draft.kind !== 'numpy' && !!comparison.value?.items.some(item => item.status === 'pending')))
})
const canStart = computed(() => state.value?.locked ? state.value.confirmed : !inspecting.value &&
  (!state.value?.plan || (state.value.plan.ready && !edited.value && !feedback.value.trim())) &&
  !!draft.value && !requiredInput.value && !checking.value && !previewError.value && !missing.value && !stale.value)

function resetDraft(value: Draft) {
  draft.value = JSON.parse(JSON.stringify(value))
  names.value = value.kind === 'integer' ? value.variables.join(', ') : ''
}
function setNames(event: Event) {
  names.value = (event.target as HTMLInputElement).value
  if (draft.value?.kind === 'integer') draft.value.variables = names.value.split(/[\s,，、]+/).filter(Boolean)
}
function addRow() {
  if (draft.value?.kind === 'integer') draft.value.constraints.push('')
}
function removeRow(index: number) {
  if (draft.value?.kind === 'integer') draft.value.constraints.splice(index, 1)
}
function blankTable(kind: Exclude<Draft['kind'], 'integer'>, table?: TableSample): Draft {
  const ref = { filename: table?.filename || '', sheet: table?.sheet || '' }
  if (kind === 'numpy') {
    const current = draft.value?.kind === 'numpy' ? draft.value : { bindings: [{ name: '' }], code: '', outputs: [] }
    return { ...ref, kind, code: current.code, outputs: current.outputs,
      bindings: current.bindings.map(b => ({ name: b.name, column: '' })) }
  }
  if (kind === 'formula') {
    const current = draft.value?.kind === 'formula' ? draft.value : { equations: '', grid: '', bounds: '', points: '' }
    return { ...current, ...ref, kind, x: '', y: '' }
  }
  return kind === 'route'
    ? { ...ref, kind, tail: '', head: '', weight: '', capacity: '', start: '', end: '', unit: '' }
    : { ...ref, kind, x: '', y: '' }
}
const alternate: Partial<Record<Draft['kind'], Draft>> = {}
async function openRecipe(kind: 'formula' | 'numpy') {
  selectKind(kind)
  await nextTick()
  if (editor.value) {
    editor.value.open = true
    editor.value.querySelector?.<HTMLElement>('select, input, textarea')?.focus()
  }
}
function selectKind(kind: Draft['kind']) {
  if (!draft.value || draft.value.kind === kind || !state.value) return
  alternate[draft.value.kind] = draft.value
  const tables = state.value.tables
  const empty: Draft = kind === 'integer'
    ? { kind, variables: [], sense: '', objective: '', constraints: [''] }
    : blankTable(kind, tables.length === 1 ? tables[0] : undefined)
  resetDraft(alternate[kind] ?? (state.value.suggestion.kind === kind ? state.value.suggestion : empty))
  error.value = ''
}
function selectTable(event: Event) {
  if (!draft.value || draft.value.kind === 'integer') return
  resetDraft(blankTable(draft.value.kind, state.value?.tables[Number((event.target as HTMLSelectElement).value)]))
}
function swap() {
  const item = draft.value
  if (item?.kind === 'regression' || item?.kind === 'formula') [item.x, item.y] = [item.y, item.x]
}
function adopt() {
  if (!state.value || (dirty.value && !window.confirm('使用建议替换当前未保存的条件？'))) return
  resetDraft(state.value.suggestion)
  error.value = ''
}

let active = true
let poll: number | undefined
let timer: number | undefined
let generation = 0
function cancelPreview() {
  generation++
  if (timer !== undefined) window.clearTimeout(timer)
  timer = undefined
  checking.value = false
  previewError.value = ''
}
function scheduleReview() {
  cancelPreview()
  const previous = state.value
  if (!previous?.review || previous.locked || !active) return
  if (!edited.value) {
    comparison.value = previous.review
    resolutions.value = previous.resolutions ?? []
    return
  }
  resolutions.value = []
  comparison.value = undefined
  checking.value = true
  const current = generation
  const body = JSON.stringify({ source_digest: previous.source_digest, version: previous.version, draft: draft.value })
  timer = window.setTimeout(async () => {
    if (current !== generation) return
    try {
      const response = await fetch(url + '/model-sheet/review', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body,
      })
      const data = await response.json()
      if (current !== generation) return
      if (!response.ok) {
        stale.value = response.status === 409
        throw new Error(typeof data.detail === 'string' ? data.detail : '请检查字段长度和数量。')
      }
      comparison.value = data
    } catch (err) {
      if (current === generation) previewError.value = err instanceof Error ? err.message : '核对未完成。'
    } finally {
      if (current === generation) checking.value = false
    }
  }, 240)
}
watch(() => JSON.stringify(draft.value), () => {
  if (state.value?.review && !state.value.locked) {
    error.value = ''
    scheduleReview()
  }
})
function review(payload: SheetState) {
  cancelPreview()
  const first = !state.value
  state.value = payload
  if (first && payload.version === 0 && !payload.locked && payload.draft.kind !== 'formula' && payload.draft.kind !== 'numpy') {
    feedback.value = payload.return_feedback ?? ''
  }
  for (const kind of Object.keys(alternate)) delete alternate[kind as Draft['kind']]
  comparison.value = payload.review
  resolutions.value = payload.resolutions ?? []
  resetDraft(payload.draft)
  stale.value = false
  if (payload.ai.status === 'running' && active) {
    poll = window.setTimeout(() => load(), 1800)
  }
}

async function call(action: '' | 'save' | 'edit' | 'confirm' | 'suggest' | 'plan/edit') {
  if (operation.value || !active) return false
  operation.value = action || 'load'
  error.value = ''
  try {
    const previous = state.value
    const body = action && previous ? {
      source_digest: previous.source_digest, version: previous.version,
      ...(action === 'plan/edit' ? { feedback: feedback.value } : {}),
      ...(action === 'confirm' && previous.plan ? { plan_key: previous.plan.key } : {}),
      ...(['confirm', 'save'].includes(action) ? { draft: draft.value } : {}),
      ...(['confirm', 'save'].includes(action) && resolutions.value.length ? { resolutions: resolutions.value } : {}),
      ...(['confirm', 'suggest'].includes(action) ? { confirm: true } : {}),
    } : undefined
    const suffix = !action || action === 'save' ? '' : '/' + action
    const res = await fetch(url + '/model-sheet' + suffix, body ? {
      method: action === 'save' ? 'PUT' : 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    } : undefined)
    const data = await res.json()
    if (!active) return false
    if (!res.ok) {
      stale.value = res.status === 409
      if (action === 'suggest' || previous?.ai.status === 'running') emit('refresh', props.taskId)
      throw new Error(typeof data.detail === 'string' ? data.detail : '请检查模型字段、长度和数量。')
    }
    review(data)
    if (action === 'plan/edit' || !action && previous && previous.ai.status !== 'running') feedback.value = ''
    if (action === 'suggest' || previous?.ai.status === 'running') {
      const detail = await fetch(url).then(res => res.json())
      if (detail.model_budget && active) emit('budget', props.taskId, detail.model_budget)
    }
    return true
  } catch (err) {
    error.value = err instanceof Error ? err.message : '暂时无法连接工作台，请重新读取。'
    return false
  } finally {
    operation.value = ''
  }
}

async function load() {
  if (unsaved.value && !window.confirm('重新读取会放弃本页未保存的修改，是否继续？')) return
  await call('')
}
function receivePlan(payload: unknown) {
  if (!active) return
  error.value = ''
  feedback.value = ''
  review(payload as SheetState)
}
function receiveAuthorization(payload: unknown) {
  if (!active) return
  const received = payload as SheetState
  authorizing.value = false
  operation.value = ''
  if (!received?.confirmed || !received.agent_execution || !received.locked ||
      received.plan?.key !== state.value?.plan?.key || received.source_digest !== state.value?.source_digest ||
      received.version !== (state.value?.version ?? 0) + 1) {
    stale.value = true
    error.value = '未收到有效的工具授权，尚未启动。请重新读取并核对。'
    return
  }
  review(received)
  emit('start', props.taskId)
}
async function requestFailed(message: string, status: number) {
  if (status === 422) {
    const text = feedback.value
    await call('')
    feedback.value = text
  } else {
    stale.value = true
    if (status === 409) emit('refresh', props.taskId)
  }
  error.value = message
}
function applyFeedback() {
  if (!disabled.value && !dirty.value && feedback.value.trim()) return call('plan/edit')
}
const save = () => call('save')
const unlock = () => call('edit')
async function confirm() {
  if (!canStart.value || busy.value || stale.value || authorizing.value) return
  if (!state.value?.confirmed && !await call('confirm')) return
  if (state.value?.confirmed && active) emit('start', props.taskId)
}
async function requestSuggestion() {
  if (!state.value?.ai.available || disabled.value) return
  if (dirty.value && !await save()) return
  await call('suggest')
}
async function stopSuggestion() {
  if (!window.confirm('确认中止本次建议？已经发生的用量将保留。')) return
  try {
    await fetch(url, { method: 'DELETE' })
    if (active) emit('refresh', props.taskId)
  } catch {
    error.value = '未确认请求已停止，请从项目查看最新状态。'
  }
}
async function addTable(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file || !state.value || disabled.value) return
  const body = new FormData()
  body.append('sheet_revision', JSON.stringify({ source_digest: state.value.source_digest, version: state.value.version }))
  body.append('file', file)
  body.append('purpose', 'supplementary_data')
  operation.value = 'upload'
  try {
    const res = await fetch(url + '/upload', { method: 'POST', body })
    if (!res.ok) {
      stale.value = res.status === 409
      throw new Error((await res.json()).detail || '上传失败。')
    }
  } catch (err) {
    error.value = err instanceof Error ? err.message : '无法上传文件。'
    return
  } finally {
    operation.value = ''
  }
  const before = draft.value
  if (!await call('') || !before || before.kind === 'integer') return
  if (before.kind === 'formula') {
    const tables = state.value.tables.filter(t => t.filename === file.name)
    resetDraft({ ...before, filename: tables.length === 1 ? file.name : '', sheet: tables.length === 1 ? tables[0].sheet : '',
      x: '', y: '' })
  } else if (before.kind === 'numpy') {
    const tables = state.value.tables.filter(t => t.filename === file.name)
    resetDraft({ ...before, filename: tables.length === 1 ? file.name : '', sheet: tables.length === 1 ? tables[0].sheet : '',
      bindings: before.bindings.map(b => ({ name: b.name, column: '' })) })
  } else if (state.value.draft.kind === 'integer') selectKind(before.kind)
}
function guard(event: BeforeUnloadEvent) {
  if (!unsaved.value) return
  event.preventDefault()
  event.returnValue = ''
}
watch(unsaved, value => emit('dirty', value))
onMounted(() => {
  window.addEventListener('beforeunload', guard)
  void load()
})
onBeforeUnmount(() => {
  active = false
  cancelPreview()
  if (poll !== undefined) window.clearTimeout(poll)
  window.removeEventListener('beforeunload', guard)
})
</script>

<style scoped>
.review { max-width: 750px; margin: 8px auto; color: var(--text); font-size: 14px; line-height: 1.65; overflow-wrap: anywhere; }
.heading, .row, .mode, .actions, .group-head, .boundary { display: flex; gap: 10px; align-items: center; }
.heading, .group-head, .boundary { justify-content: space-between; }
.heading { margin-bottom: 18px; }
h1 { font-size: 27px; line-height: 1.3; }
h2, label { font-size: 15px; font-weight: 600; }
small, .heading span, .empty, .boundary { color: var(--muted); font-size: 13px; font-weight: 400; }
label small, summary small, h2 small { margin-left: 6px; }
.original { margin-bottom: 16px; padding: 12px 18px; background: #ebf0f9; border-radius: 10px; }
summary { cursor: pointer; color: var(--blue); font-weight: 600; }
.original p { font-size: 14px; margin-top: 6px; white-space: pre-wrap; max-height: 20vh; overflow-y: auto; }
.editor { background: white; border-radius: 14px; border: 1px solid var(--line); box-shadow: var(--shadow-sm); }
.mode { padding: 0 24px; border-bottom: 1px solid var(--line); gap: 26px; }
.mode button { padding: 14px 0 11px; border-bottom: 3px solid transparent; color: var(--muted); }
.mode button[aria-pressed=true] { color: var(--blue); border-color: var(--blue); }
.body { display: grid; gap: 17px; padding: 20px 24px; grid-template-columns: minmax(0, 1fr); }
.group { display: grid; gap: 7px; min-width: 0; grid-template-columns: minmax(0, 1fr); }
.row input { flex: 1; }
.row select { width: auto; }
button {
  color: var(--blue); font-weight: 550; cursor: pointer; background: transparent;
  border: none; min-height: 32px; white-space: nowrap;
}
button:disabled { cursor: not-allowed; opacity: .55; }
button.link:hover:not(:disabled) { text-decoration: underline; }
input, select {
  min-width: 0; width: 100%; height: 41px; background: #fff; color: var(--text);
  border: 1px solid #c9d2e0; border-radius: 7px; font-size: 15px; font-weight: 450; padding: 6px 12px;
}
input { font-family: Consolas, 'Microsoft YaHei', monospace; }
input:disabled, select:disabled { background: #f4f7fb; color: #475871; }
input:focus, select:focus { outline: none; border-color: #7395d1; box-shadow: 0 0 0 3px #e4ecfa; }
.remove { font-size: 22px; color: var(--muted); width: 36px; border-radius: 6px; height: 38px; }
.remove:hover { background: #fff0ed; color: #b53d20; }
.unresolved { padding: 12px 15px; background: #fff6e5; border-radius: 8px; color: #85430d; }
.unresolved ul { max-height: 8em; overflow-y: auto; margin: 4px 0; padding-left: 18px; }
.unresolved p { font-size: 13px; }
.boundary { border-top: 1px solid var(--line); padding-top: 14px; flex-wrap: wrap; }
.column-choice { display: grid; grid-template-columns: minmax(0,1fr) auto minmax(0,1fr); gap: 16px; align-items: end; }
.swap { height: 41px; }
.preview { min-width: 0; overflow-x: auto; border: 1px solid var(--line); border-radius: 8px; }
table { width: 100%; border-collapse: collapse; text-align: left; font-variant-numeric: tabular-nums; }
td, th { padding: 5px 14px; white-space: nowrap; }
th { background: #f3f6fb; font-weight: 600; }
td { border-top: 1px solid var(--line); }
.add-data { display: block; margin-top: 12px; }
.ai { margin: 12px 0; padding: 8px 4px; }
.ai p, .ai button { margin-top: 8px; }
.ai p { color: #42516a; }
.actions { flex-wrap: wrap; margin-top: 16px; }
.actions .link { margin-right: auto; }
.primary, .secondary { border-radius: 8px; padding: 10px 18px; line-height: 1.5; border: 1px solid var(--blue); }
.primary { color: white; background: var(--blue); }
.primary:hover:not(:disabled) { background: var(--blue-dark); }
.secondary { background: white; border-color: #d1dbea; }
.required { color: var(--muted); margin-top: 8px; }
[role="alert"] { color: #a33017; margin-top: 12px; }
.plan { background: white; border-radius: 14px; padding: 20px 24px; border: 1px solid var(--line); margin-bottom: 12px; }
.plan p { line-height: 1.75; white-space: pre-wrap; }
.plan h2:not(:first-child), .plan h3 { margin-top: 12px; }
.plan h3 { font-size: 14px; }
.plan .group-head span, .plan .note { font-size: 13px; color: var(--muted); }
.plan .group-head { flex-wrap: wrap; gap: 4px 12px; }
.shortcut { margin-right: auto; }
.equations { font-family: Consolas, 'Microsoft YaHei', monospace; white-space: pre-wrap; }
.options { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; }
.help { color: var(--muted); font-size: 13px; }
.help details, .help details p { margin-top: 6px; }
.help code { color: var(--text); }
.body .scope { margin: 0; }
.body textarea:disabled { background: #f4f7fb; }
.plan .note, .plan details, .plan .unresolved { margin-top: 12px; }
.plan ul, .plan ol { padding-left: 21px; }
.scope { background: #f0f5ff; color: #173e7c; padding: 11px 15px; border-radius: 8px; margin: 14px 0; }
.scope p { font-size: 15px; }
.refine { padding-top: 14px; border-top: 1px solid var(--line); margin-top: 14px; }
.refine summary { margin-bottom: 6px; }
textarea { width: 100%; padding: 9px 12px; resize: vertical; background: white; color: var(--text);
  border: 1px solid #c9d2e0; border-radius: 8px; font-size: 14px; line-height: 1.5; vertical-align: top; }
.refine-actions { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; margin-top: 10px; }
.refine-actions small { margin-right: auto; }
.refine-actions .secondary { padding: 7px 13px; min-height: 38px; }
.route-fields { display: grid; grid-template-columns: repeat(2, minmax(0,1fr)); gap: 10px 16px; }
.editor > summary { padding: 12px 20px; }
.source-review { margin-top: 14px; }
.editor > summary + .mode { border-top: 1px solid var(--line); }
@media (max-width: 600px) {
  .plan { padding: 14px; }
  .refine-actions small { width: 100%; }
  .refine-actions textarea, textarea { font-size: 16px; }
  .mode { display: grid; grid-template-columns: repeat(2,minmax(0,1fr)); gap: 0 12px; }
  .options { grid-template-columns: minmax(0,1fr); }
  .editor > summary { padding: 12px 14px; }
}
@media (max-width: 600px) {
  .review { margin-top: 2px; }
  h1 { font-size: 23px; }
  .body { padding: 14px; gap: 14px; }
  .mode { padding: 0 14px; }
  .column-choice { gap: 7px; }
  .actions { gap: 7px; }
  .primary, .secondary { padding: 10px; }
  input, select { padding-inline: 8px; font-size: 16px; }
  .original { padding: 10px 14px; }
  .row { gap: 6px; }
  .remove { width: 28px; }
}
</style>
