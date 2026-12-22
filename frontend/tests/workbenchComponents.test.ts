import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import test from 'node:test'
import { runInNewContext } from 'node:vm'
import ts from 'typescript'
import { createRenderer, createSSRApp, h, nextTick } from 'vue'
import { compileScript, parse } from 'vue/compiler-sfc'
import { renderToString } from 'vue/server-renderer'
import * as layers from '../src/verificationLayers.ts'
import * as modes from '../src/constants/workflowModes.ts'

const require = createRequire(import.meta.url)

// Compile the project's own SFCs in memory so the tests exercise the template and setup together.
function component(file: string, fetch?: typeof globalThis.fetch, browser: Record<string, any> = {}) {
  const filename = new URL('../src/components/' + file, import.meta.url)
  const { descriptor } = parse(readFileSync(filename, 'utf8'), { filename: file })
  const { content } = compileScript(descriptor, { id: file, inlineTemplate: true })
  const js = ts.transpileModule(content, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
  })
  const exports: Record<string, any> = {}
  runInNewContext(js.outputText, {
    exports, fetch, console, FormData, File, URL, WebSocket: browser.WebSocket, document: browser.document,
    window: { addEventListener() {}, removeEventListener() {}, setTimeout() {}, ...browser },
    require(id: string) {
      browser.loadedModules?.add(id)
      if (id === 'vue') return {
        ...require('vue'), Transition: (_: any, { slots }: any) => slots.default(),
        vModelText: {}, vModelDynamic: {}, vModelSelect: {},
      }
      if (id === '../verificationLayers') return layers
      if (id === '../constants/workflowModes') return modes
      if (id.endsWith('.css')) return {}
      if (id === 'marked-katex-extension') return { default: require(id) }
      if (id === '../ui/BaseSelect.vue') return { default: component('ui/BaseSelect.vue') }
      if (id.endsWith('.vue')) return { __esModule: true, default: component(id.replace(/^\.\/(components\/)?/, ''), fetch, browser) }
      return require(id)
    },
  })
  return exports.default
}

const ChatView = component('ChatView.vue')

function chat(taskType: string, result: Record<string, unknown>) {
  const props = {
    taskId: 'sample', taskType, progress: 1, stage: 'done',
    messages: [{ type: 'result', data: result }], result,
  }
  return renderToString(createSSRApp({
    render: () => h(ChatView, props, { 'guidance-actions': () => '补充数据并重新建模' }),
  }))
}

test('artifact links use the active task ID under custom Windows and POSIX work directories', async () => {
  for (const base of ['D:\\项目文件\\custom\\sample\\', '/srv/private/tasks/sample/', '']) {
    const html = await chat('guidance', {
      status: 'completed', notebook_path: base + 'notebook.ipynb', markdown_path: base + 'guidance.md',
    })
    assert.match(html, /href="\/output\/sample\/notebook\.ipynb"/)
    assert.match(html, /href="\/api\/tasks\/sample\/guidance\.md"/)
    const paper = await chat('polish', {
      status: 'completed', paper_path: base + 'res_v3.md', docx_path: base + 'res_v3.docx',
    })
    assert.match(paper, /href="\/output\/sample\/res_v3\.md"/)
    assert.match(paper, /href="\/output\/sample\/res_v3\.docx"/)
    assert.doesNotMatch(html + paper, /custom|private|D%3A/)
  }
})

test('dependency blockers identify the upstream tasks and describe recovery in Chinese', async () => {
  const html = await chat('guidance', {
    status: 'partial', capability_coverage: [{
      subproblem_id: 'gamma', coverage_status: 'blocked',
      blocking_reasons: ['upstream subproblems are blocked: beta, delta Full diagnostic: modeling_failure_gamma.json.'],
      recovery_actions: ["Regenerate this subproblem's Model IR from its locked facts and available evidence, then submit it for review again."],
    }],
  })
  assert.match(html, /依赖.*beta、delta/)
  assert.match(html, /补齐.*重新建模/)
  assert.doesNotMatch(html, /Full diagnostic|upstream subproblems|Regenerate this/)
})

test('a blocked task can have a passing diagnostic audit and a concrete recovery action', async () => {
  const html = await chat('guidance', {
    status: 'blocked', audit_status: 'PASS', paper_path: 'guidance.md',
    capability_coverage: [{
      subproblem_id: 'sp1', coverage_status: 'blocked',
      blocking_reasons: ['缺少 observations.xlsx'], recovery_actions: ['请上传原始工作簿'],
    }],
  })
  assert.match(html, /任务已阻断/)
  assert.match(html, /报告审计通过/)
  assert.match(html, /缺少 observations.xlsx/)
  assert.match(html, /请上传原始工作簿/)
  assert.match(html, /补充数据并重新建模/)
  assert.doesNotMatch(html, /审计未通过|指导方案已生成|✅ 完成/)
})

test('audit failure is displayed separately and partial results are labelled', async () => {
  const blocked = await chat('guidance', {
    status: 'blocked', audit_status: 'BLOCK',
    audit_blocks: [{ type: 'fact_trace_mismatch', location: '题面事实追踪', fix: '重新核对原始题面' }],
  })
  assert.match(blocked, /报告审计未通过/)
  assert.match(blocked, /题面事实追踪/)
  assert.match(blocked, /重新核对原始题面/)
  assert.doesNotMatch(blocked, /参数来源或数值追踪仍需修复/)
  const partial = await chat('guidance', { status: 'partial', audit_status: 'PASS' })
  assert.match(partial, /部分子题已完成/)
  assert.match(partial, /报告审计通过/)
  assert.doesNotMatch(partial, /✅ 完成/)
})

test('failure and cancellation take priority over success, even with a saved artifact', async () => {
  for (const kind of ['polish', 'guidance']) {
    const failed = await chat(kind, { status: 'failed', error_message: '读取失败', paper_path: 'old.md' })
    assert.match(failed, /任务失败/)
    assert.match(failed, /读取失败/)
    assert.doesNotMatch(failed, /润色完成|>OK<|✅ 完成|结果已生成|指导方案已生成/)
    const cancelled = await chat(kind, { status: 'cancelled' })
    assert.match(cancelled, /任务已停止/)
    assert.doesNotMatch(cancelled, /润色完成|>OK<|✅ 完成/)
  }
  assert.match(await chat('polish', { status: 'completed' }), /润色完成/)
  assert.match(await chat('guidance', {
    status: 'completed', audit_status: 'PASS',
    verification_layers: { execution_verified: 'passed', evidence_supported: 'passed', model_adequate: 'passed' },
  }), /三层验证通过/)
})

test('a cancelled socket can leave no result payload', async () => {
  const html = await renderToString(createSSRApp(ChatView, {
    taskId: 'cancelled', taskType: 'guidance', stage: 'done', progress: 1,
    messages: [], status: 'cancelled', result: null,
  }))
  assert.match(html, /任务已停止/)
  assert.doesNotMatch(html, /✅ 完成|停止任务|下载工作区/)
})

// A small Vue rendering host drives the actual selects and save button without a browser.
function mount(fetch: typeof globalThis.fetch, file = 'SettingsPage.vue', browser: Record<string, any> = {}, props: Record<string, any> = {}) {
  function element(tag: string, text = '') {
    return { tag, text, children: [] as any[], props: {} as Record<string, any>, parent: null as any }
  }
  type Node = ReturnType<typeof element>
  function insert(node: Node, parent: Node, anchor?: Node | null) {
    node.parent = parent
    parent.children.splice(anchor ? parent.children.indexOf(anchor) : parent.children.length, 0, node)
  }
  const renderer = createRenderer<Node, Node>({
    createElement: tag => element(tag),
    createText: value => element('text', value),
    createComment: () => element('comment'),
    patchProp(node, key, _, value) { node.props[key] = value },
    setElementText(node, text) { node.text = text },
    setText(node, text) { node.text = text },
    insert,
    remove(node) { node.parent.children.splice(node.parent.children.indexOf(node), 1) },
    insertStaticContent(content, parent, anchor) {
      const node = element('static', content)
      insert(node, parent, anchor)
      return [node, node]
    },
    parentNode: node => node.parent,
    nextSibling: node => node.parent.children[node.parent.children.indexOf(node) + 1] ?? null,
  })
  const root = element('root')
  const app = renderer.createApp(component(file, fetch, browser), props)
  app.mount(root)
  function all(node: Node): Node[] { return [node, ...node.children.flatMap(all)] }
  const text = (node = root) => all(node).map(n => n.text).join('')
  function action(label: string) {
    const button = all(root).find(node => ['button', 'a'].includes(node.tag) && text(node).includes(label))
    assert.ok(button, 'button missing: ' + label)
    assert.ok(!button.props.disabled)
    return () => button.props.onClick({ stopPropagation() {}, preventDefault() {} })
  }
  async function click(label: string) {
    await action(label)()
    await nextTick()
    await new Promise(resolve => setImmediate(resolve))
  }
  const nodes = (tag: string) => all(root).filter(node => node.tag === tag)
  async function upload(...files: File[]) {
    const input = nodes('input').find(item => item.props.type === 'file')
    assert.ok(input)
    await input.props.onChange({ target: { files, value: '' } })
    await nextTick()
  }
  return { text, click, action, app, nodes, upload }
}

test('settings prioritize plan and explanation with a deliberate save scoped to the coordinator', async () => {
  let saved: Record<string, string> = {
    DEFAULT_MODEL: 'mimo/previous', MODELER_MODEL: 'older/model', WRITER_MODEL: 'older/writer',
  }
  const updates: Record<string, string>[] = []
  const page = mount(async (url, init) => {
    if (init?.method === 'POST') {
      assert.equal(url, '/api/config/keys')
      const values = JSON.parse(String(init.body))
      updates.push(values)
      saved = { ...saved, ...values }
      return Response.json({})
    }
    if (url === '/api/config/keys') return Response.json(saved)
    assert.equal(url, '/api/config/models')
    const stage = { model: saved.COORDINATOR_MODEL || saved.DEFAULT_MODEL, source: 'runtime',
                    key: saved.COORDINATOR_MODEL ? 'COORDINATOR_MODEL' : 'DEFAULT_MODEL' }
    return Response.json({
      models: [{ id: 'deepseek/deepseek-flash', name: 'DeepSeek Flash', provider: 'DeepSeek' }],
      effective_models: { breakdown: stage, modeling: stage, review: stage },
    })
  })
  await new Promise(resolve => setImmediate(resolve))
  assert.match(page.text(), /方案与解读.*mimo\/previous/)
  assert.ok(page.nodes('input').find(n => n.props['aria-label'] === 'DeepSeek API Key' && n.props.type === 'password'))
  assert.equal(page.nodes('details').filter(n => !n.props.open).length, 2)
  assert.match(page.text(), /代理和其他服务商/)
  assert.match(page.text(), /默认模型与旧项目设置/)
  assert.doesNotMatch(page.text(), /写作手模型|润色模型/)
  await page.click('选择 DeepSeek Flash')
  assert.deepEqual(updates, [])
  assert.match(page.text(), /待保存/)
  await page.click('保存模型设置')
  assert.deepEqual(updates, [{ COORDINATOR_MODEL: 'deepseek/deepseek-flash' }])
  assert.match(page.text(), /方案与解读.*deepseek\/deepseek-flash/)
  assert.equal(saved.DEFAULT_MODEL, 'mimo/previous')
  assert.equal(saved.WRITER_MODEL, 'older/writer')
  page.app.unmount()
})

test('the settings form clears saved models and refreshes the effective guidance configuration', async () => {
  let saved: Record<string, string> = { DEFAULT_MODEL: 'openai/gpt-4.1' }
  const updates: Record<string, string>[] = []
  const page = mount(async (url, init) => {
    if (init?.method === 'POST') {
      const values = JSON.parse(String(init.body))
      updates.push(values)
      saved = { ...saved, ...values }
      return Response.json({ keys: saved })
    }
    if (url === '/api/config/keys') return Response.json(saved)
    assert.equal(url, '/api/config/models')
    const stage = {
      model: saved.DEFAULT_MODEL || 'deepseek/deepseek-flash',
      source: saved.DEFAULT_MODEL ? 'runtime' : 'environment',
      key: 'DEFAULT_MODEL',
    }
    return Response.json({
      models: [{ id: 'openai/gpt-4.1', name: 'GPT-4.1', provider: 'OpenAI' }],
      effective_models: { breakdown: stage, modeling: stage, review: stage },
    })
  })
  await new Promise(resolve => setImmediate(resolve))
  await page.click('GPT-4.1')
  await page.click('使用 .env 配置')
  await page.click('保存模型设置')
  assert.equal(updates.length, 1)
  assert.equal(updates[0].DEFAULT_MODEL, '')
  assert.match(page.text(), /拆题.*deepseek\/deepseek-flash.*建模.*deepseek\/deepseek-flash.*审核.*deepseek\/deepseek-flash/)
  assert.match(page.text(), /环境配置/)
  assert.match(page.text(), /题面.*数据.*工具/)
  page.app.unmount()
})

test('clearing a saved compatibility URL immediately refreshes dispatch while retaining API keys', async () => {
  let endpoint = 'https://api.deepseek.com'
  let update: Record<string, string> = {}
  const page = mount(async (url, init) => {
    if (init?.method === 'POST') {
      update = JSON.parse(String(init.body))
      endpoint = update.OPENAI_BASE_URL ?? endpoint
      return Response.json({})
    }
    if (url === '/api/config/keys') return Response.json({ OPENAI_BASE_URL: endpoint, OPENAI_API_KEY: '****' })
    const stage = {
      model: endpoint ? 'deepseek/deepseek-v4-flash' : 'openai/gpt-4.1',
      configured_model: 'openai/gpt-4.1', source: 'environment', key: 'DEFAULT_MODEL',
    }
    return Response.json({ models: [], effective_models: { breakdown: stage, modeling: stage, review: stage } })
  })
  await new Promise(resolve => setImmediate(resolve))
  assert.match(page.text(), /deepseek-v4-flash/)
  const field = page.nodes('input').find(n => n.props.placeholder === 'https://api.openai.com/v1')
  assert.ok(field)
  field.props['onUpdate:modelValue']('')
  await page.click('保存 API Key')
  assert.deepEqual(update, { OPENAI_BASE_URL: '' })
  assert.doesNotMatch(page.text(), /deepseek-v4-flash/)
  page.app.unmount()
})

const quotedBudget = {
  max_calls: 12, max_tokens: 250000, max_seconds: 720, max_cny: '2',
  rate_cny_per_million: '8', models: ['deepseek/deepseek-flash'],
  calls_total: 0, known_tokens: 0, charged_tokens: 0, unknown_usage_calls: 0, conservative_cny: '0',
}

function workbench(hash = '', options: {
  invalid?: boolean; invalidWorkbook?: boolean; finished?: boolean; running?: boolean
  staleMessages?: boolean; staleHistory?: boolean; messages?: unknown[]
  pending?: Record<string, any>; failUpload?: boolean; budget?: Record<string, any>; failed?: boolean
  revision?: string; withdrawn?: boolean; archivedKind?: 'writing' | 'polish'; archiveRunning?: boolean; archivedReport?: boolean
  sheet?: any; badDraft?: boolean; guidedResult?: any; invalidReview?: boolean
  preview?: (draft: any) => Promise<Response>
} = {}) {
  const requests: { url: string, body: any }[] = []
  const sockets: any[] = []
  const downloads: string[] = []
  const timers = new Set<number>()
  const browser = {
    loadedModules: new Set<string>(),
    location: { protocol: 'http:', host: 'localhost', pathname: '/', search: '', hash },
    history: { replaceState() {} },
    setInterval() { timers.add(1); return 1 }, clearInterval(id: number) { timers.delete(id) },
    setTimeout(fn: () => void) { if (options.preview) queueMicrotask(fn); return 1 }, clearTimeout() {},
    confirm() { return true },
    document: {
      createElement() { return { download: '', click() { downloads.push(this.download) } } },
    },
    alert(message: string) { assert.fail(message) },
    WebSocket: class {
      url: string
      constructor(url: string) { this.url = url; sockets.push(this) }
      close() {}
    },
  }
  const page = mount(async (url, init) => {
    const path = String(url)
    if (path === '/api/examples/observations.xlsx') return new Response('sample-workbook')
    if (path.endsWith('/plan/preview') || path.endsWith('/explain/preview') || path.endsWith('/execute/preview')) {
      requests.push({ url: path, body: JSON.parse(String(init?.body)) })
      return Response.json({ available: true, model: 'deepseek/deepseek-flash', input: { purpose: '测试发送范围' },
        request_key: 'b'.repeat(64), destination: 'https://api.deepseek.com', reserved_tokens: 5000,
        ...(path.endsWith('/execute/preview') ? {
          tools: [{ function: { name: 'run_python_plan' } }], system_prompt: '按批准顺序执行', output_limit: 2048,
        } : {}), reserved_cny: '0.04', budget: { ...quotedBudget, max_calls: 4 } })
    }
    if (path.includes('/result-review') && options.guidedResult) {
      const body = JSON.parse(String(init?.body))
      requests.push({ url: path, body })
      const review = options.guidedResult.result_review
      if (options.invalidReview) options.invalid = true
      if (options.invalid || body.key !== review.key) return Response.json({ detail: '版本冲突' }, { status: 409 })
      if (path.endsWith('/explain')) {
        Object.assign(review, { origin: 'ai', insight: '考察权重稳定性', question: '是否存在拥堵？', key: 'f'.repeat(64) })
        return Response.json({ updated: true })
      }
      const next_task_id = body.action === 'return' ? 'child' : ''
      if (next_task_id) {
        options.sheet = { ...planned().sheet, return_feedback: body.feedback }
        options.pending = pendingInfo
      }
      Object.assign(review, { status: next_task_id ? 'returned' : 'accepted', feedback: body.feedback, next_task_id })
      return Response.json(review)
    }
    if (path.includes('/model-sheet') && options.sheet) {
      if (!init?.method || init.method === 'GET') return Response.json(options.sheet)
      const body = JSON.parse(String(init.body))
      requests.push({ url: path, body })
      const state = options.sheet
      if (body.version !== state.version || body.source_digest !== state.source_digest) {
        return Response.json({ detail: '请重新核对' }, { status: 409 })
      }
      if (path.endsWith('/review')) return options.preview!(body.draft)
      if (path.endsWith('/confirm') && options.badDraft) {
        return Response.json({ detail: '目标函数需要线性表达式' }, { status: 400 })
      }
      if (path.endsWith('/plan/edit')) {
        state.draft = { ...road, weight: '距离', unit: '公里' }
        state.plan = { ...state.plan, key: 'a'.repeat(64), draft: state.draft, scope: '累计距离最少' }
      }
      if (path.endsWith('/plan')) {
        state.plan = { ...state.plan, origin: 'ai', method: '模拟模型方案', key: '3'.repeat(64) }
      }
      const agent_execution = path.endsWith('/execute') && !options.badDraft
      const confirmed = (path.endsWith('/confirm') || agent_execution) && body.confirm === true
      options.sheet = {
        ...state, version: state.version + 1, confirmed, locked: confirmed, agent_execution,
        draft: body.draft || state.draft,
        resolutions: body.resolutions ?? state.resolutions,
        ...(path.endsWith('/suggest') ? {
          origin: 'ai', suggestion: { ...state.draft, objective: '4x + y' },
          ai: { ...state.ai, status: 'returned', available: false },
        } : {}),
      }
      return Response.json(options.sheet)
    }
    if (init?.method === 'POST') {
      const body = init.body instanceof FormData ? init.body : JSON.parse(String(init.body))
      requests.push({ url: path, body })
      if (path.endsWith('/upload') && options.failUpload) {
        return Response.json({ detail: '文件未上传完整' }, { status: 400 })
      }
      if (path === '/api/examples/preview') {
        if (options.invalidWorkbook) return Response.json({ detail: '工作表缺少 x1' }, { status: 400 })
        return Response.json({ sheet: 'observations', columns: ['x1', 'y1'], row_count: 11, rows: [[10, 8.04]] })
      }
      if (path.endsWith('/usage/reconcile')) {
        const updated = { ...options.budget, unsettled: null, reconciliation: { ...body, source: 'user' },
          charged_tokens: body.total_tokens + options.budget!.known_tokens }
        return Response.json({ task_id: 'original', status: 'failed', model_budget: updated })
      }
      return Response.json({ task_id: path.includes('remodel') ? 'child' : 'original',
        offline_example: body.offline_example || (path.includes('remodel') && requests[0]?.body?.offline_example) || '',
        model_budget: options.budget })
    }
    if ((path.endsWith('/messages') && options.staleMessages)
        || (path.startsWith('/api/history/') && options.staleHistory)) {
      return Response.json({ detail: { message: '报告或发布证据已变化，请重新核验。' } }, { status: 409 })
    }
    if (path.endsWith('/messages')) return Response.json({ messages: options.messages ?? [], model_budget: options.budget })
    if (path.endsWith('/workspace.zip')) {
      return new Response('bytes', { headers: { 'X-Workspace-SHA256': 'a'.repeat(64) } })
    }
    if (options.revision || options.archivedKind) {
      const details = {
        task_id: 'child', task_type: options.archivedKind ?? 'polish', is_revision: !!options.revision,
        read_only: true, has_guidance: !!options.archivedReport, has_paper: !options.withdrawn && !options.pending && !options.archiveRunning,
        status: options.archiveRunning ? 'running' : options.pending ? 'pending' : 'completed', primary_artifact_type: options.archivedReport ? 'guidance' : 'paper',
        guidance_origin: options.revision ? { task_id: 'original', status: options.revision } : undefined,
        revision_sha256: 'e'.repeat(64), markdown_path: 'res.md', work_dir: 'demo',
        latest_paper: '# 建模指导', paper_version: 1, question: '原题',
        publication_invalid: options.withdrawn, auto_started: !options.pending,
        pending_inputs: options.pending, model_budget: options.budget,
      }
      if (path === '/api/history') return Response.json({ tasks: [details] })
      if (path === '/api/tasks/child' || path === '/api/history/child') return Response.json(details)
    }
    if (path === '/api/history') return Response.json({ tasks: [{
      task_id: 'regular', task_type: 'guidance', status: 'blocked', has_paper: true, question: '原题',
    }] })
    if (path === '/api/tasks/regular/delivery') {
      return Response.json({ offline_example: '', question: '原题', missing: ['约束缺少上限'], answers: [] })
    }
    if (path === '/api/history/regular') {
      return Response.json({ primary_artifact_type: 'guidance', latest_guidance: 'unverified draft' })
    }
    if (path === '/api/tasks/regular/guidance.md') {
      return options.invalid ? new Response('invalid', { status: 409 }) : new Response('verified report')
    }
    if (path.endsWith('/delivery')) {
      if (options.invalid && options.invalidReview) return Response.json({ detail: '原件变化' }, { status: 409 })
      if (options.guidedResult) return Response.json(options.guidedResult)
      if (options.budget) return Response.json({ offline_example: '', question: '原题', missing: [], answers: [] })
      if (options.invalid) return Response.json({ detail: { message: '报告已更改' } }, { status: 409 })
      const example = requests[0]?.body?.offline_example
      if (['pails', 'norris', 'cutting'].includes(example)) {
        const repair = example === 'cutting'
        return Response.json({
          offline_example: example, question: '冻结题面', answers: ['复算完成'], missing: [],
          example_mode: repair ? 'scripted_repair' : 'recorded_actions',
          example_note: repair ? '原实测阻断，离线脚本修复和模拟审核' : '原实测阻断，离线回放原模型动作',
          source_url: 'https://example.org/published',
        })
      }
      const child = path.includes('/child/')
      return Response.json({
        offline_example: child ? 'regression' : 'missing', question: '拟合直线', parent_task_id: child ? 'original' : '',
        answers: child ? ['拟合公式 y = 3.0000909091 + 0.5000909091 x'] : [],
        missing: child ? [] : ['请补充 observations.xlsx'],
      })
    }
    if (path === '/api/tasks/original' && init?.method === 'DELETE') {
      return options.finished
        ? Response.json({ detail: '任务当前不在运行中' }, { status: 400 })
        : Response.json({ message: '任务已停止' })
    }
    if ((path === '/api/tasks/original' || path === '/api/tasks/child') && options.pending) {
      return Response.json({ task_id: path.split('/').pop(), task_type: 'guidance', status: 'pending',
        modeling_mode: options.sheet ? 'guided' : 'automatic', model_confirmed: !!options.sheet?.confirmed,
        auto_started: false, pending_inputs: options.pending, model_budget: options.budget ?? quotedBudget })
    }
    if (/^\/api\/(tasks|history)\/(original|child)$/.test(path)) {
      return Response.json({ task_id: path.split('/').pop(), status: options.failed ? 'failed' : options.running ? 'running' : 'completed',
        task_type: 'guidance', modeling_mode: options.guidedResult ? 'guided' : 'automatic', model_budget: options.budget,
        primary_artifact_type: 'guidance', markdown_path: 'guidance.md', work_dir: 'demo' })
    }
    throw new Error('unexpected request ' + path)
  }, '../App.vue', browser)
  async function finish(task_id: string, status: string) {
    sockets.at(-1).onmessage({ data: JSON.stringify({
      type: 'result', data: { task_id, task_type: 'guidance', status, audit_status: 'PASS', guidance_path: 'guidance.md' },
    }) })
    await new Promise(resolve => setImmediate(resolve))
  }
  return { ...page, requests, sockets, finish, downloads, timers, loadedModules: browser.loadedModules }
}

test('offline examples never submit the regular draft, and rapid double clicks start one task', async () => {
  for (const [label, example] of [['回放整数规划', 'integer'], ['回放一元回归', 'regression']]) {
    const page = workbench()
    assert.match(page.text(), /离线示例/)
    assert.match(page.text(), /计费/)
    page.nodes('textarea')[0].props['onUpdate:modelValue']('private draft')
    const click = page.action(label)
    await Promise.all([click(), click()])
    assert.deepEqual(page.requests, [{
      url: '/api/tasks', body: { question: '', task_type: 'guidance', offline_example: example },
    }])
    assert.equal(page.sockets.length, 1)
    page.app.unmount()
  }
})

test('switching to real problems preserves a private draft and starts only the selected offline replay', async () => {
  for (const [label, example] of [['Milk Pails', 'pails'], ['Norris', 'norris'], ['截断切割', 'cutting']]) {
    const page = workbench()
    page.nodes('textarea')[0].props['onUpdate:modelValue']('private draft')
    await page.click('公开真题')
    assert.equal(page.requests.length, 0)
    assert.match(page.text(), /原实测.*阻断/)
    assert.match(page.text(), /脚本/)
    const click = page.action(label)
    await Promise.all([click(), click()])
    assert.deepEqual(page.requests, [{
      url: '/api/tasks', body: { question: '', task_type: 'guidance', offline_example: example },
    }])
    await page.finish('original', 'completed')
    assert.match(page.text(), example === 'cutting' ? /脚本修复和模拟审核/ : /回放原模型动作/)
    assert.match(page.text(), /复算完成/)
    assert.doesNotMatch(page.text(), /补充或更换工作簿|补充数据并重新建模/)
    assert.ok(page.nodes('a').some(n => n.props.href === 'https://example.org/published'))
    page.app.unmount()
  }
})

test('the seven guidance stages reach their own activity filters with a single localized line each', async () => {
  const page = workbench()
  await page.click('回放整数规划')
  const stages = ['decomposition', 'source', 'modeling', 'model_review', 'calculation', 'result_verification', 'guidance', 'done']
  for (const stage of stages) {
    const message = stage === 'done' ? 'guidance plan generated' : '任务进行中 ' + stage
    page.sockets.at(-1).onmessage({ data: JSON.stringify({
      type: 'progress', data: { stage, progress: 0.5, current_subtask: message, message, status: stage === 'done' ? 'completed' : 'running' },
    }) })
  }
  await page.finish('original', 'completed')
  for (const label of ['题目拆解', '来源核对', '假设与建模', '模型审查', '算法求解', '结果验证', '方案组织']) {
    assert.ok(page.nodes('button').some(n => page.text(n).includes(label) && page.text(n).includes('1 条')), label)
  }
  assert.doesNotMatch(page.text(), /guidance plan generated|任务进行中 calculation任务进行中 calculation/)
  page.app.unmount()
})

test('progress remains visible without duplicating events when polling and the socket alternate', async () => {
  const progress = (stage: string, fraction: number) => ({
    type: 'progress', data: { stage, progress: fraction, message: '当前阶段 ' + stage, status: 'running' },
  })
  const first = progress('decomposition', 0.1)
  const second = progress('model_review', 0.4)
  const revised = progress('model_review', 0.52)
  const page = workbench('', { messages: [first, second] })
  await page.click('回放整数规划')
  const send = async (event: unknown) => {
    page.sockets.at(-1).onmessage({ data: JSON.stringify(event) })
    await nextTick()
  }
  await send(first)
  assert.equal(page.nodes('span').find(n => n.props.class === 'progress-percent')?.text, '40%')
  await send(second)
  await send(revised)
  const count = (label: string) => page.text(page.nodes('button').find(n => page.text(n).includes(label))!)
  assert.match(count('题目拆解'), /1 条/)
  assert.match(count('模型审查'), /2 条/)
  await page.finish('original', 'completed')
  assert.match(count('模型审查'), /2 条/)
  page.app.unmount()
})

test('missing example previews a workbook and creates a linked version before uploading', async () => {
  const page = workbench()
  await page.click('补件演练')
  assert.equal(page.requests[0].body.offline_example, 'missing')
  await page.finish('original', 'blocked')
  assert.match(page.text(), /请补充 observations.xlsx/)
  assert.match(page.text(), /离线示例/)
  assert.equal(page.nodes('textarea').length, 0)
  await page.upload(new File(['fixture'], 'renamed.xlsx'))
  assert.match(page.text(), /observations.*11/)
  assert.match(page.text(), /x1.*y1.*8.04/)
  await page.click('补充数据并重新建模')
  assert.deepEqual(page.requests.map(req => req.url), [
    '/api/tasks', '/api/examples/preview', '/api/tasks/original/remodel', '/api/tasks/child/upload',
  ])
  assert.deepEqual(page.requests[2].body, { expected_uploads: [{ filename: 'observations.xlsx', purpose: 'data' }] })
  assert.equal(page.requests[3].body.get('purpose'), 'data')
  assert.equal(page.requests[3].body.get('file').name, 'observations.xlsx')
  await page.finish('child', 'completed')
  assert.match(page.text(), /拟合公式 y = 3.0000909091/)
  assert.match(page.text(), /original/)
  assert.doesNotMatch(page.text(), /请补充 observations.xlsx/)
  page.app.unmount()
})

test('reloading a completed task reads its delivery without starting a second run', async () => {
  const page = workbench('#task/child')
  await new Promise(resolve => setImmediate(resolve))
  assert.match(page.text(), /拟合公式 y = 3.0000909091/)
  assert.equal(page.sockets.length, 0)
  assert.equal(page.requests.length, 0)
  page.app.unmount()
})

const pendingInfo = {
  ready: true, primary: 'question.txt', question: '有界整数题面', offline_example: '',
  needs_source: false, files: ['limit.csv'], missing_uploads: [],
}

test('saved legacy tasks show the original inputs and budget before a deliberate start', async () => {
  const page = workbench('#task/original', { pending: pendingInfo, budget: quotedBudget })
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(page.requests.length, 0)
  assert.equal(page.sockets.length, 0)
  for (const text of ['有界整数题面', 'deepseek/deepseek-flash', '12 次', '250,000', '720 秒', '2 元']) {
    assert.ok(page.text().includes(text), text)
  }
  assert.doesNotMatch(page.text(), /未设总费用上限/)
  await page.click('启动原任务')
  assert.equal(page.sockets.length, 1)
  page.app.unmount()
})

test('guidance shows source errors without restoring retired document fields', async () => {
  const page = workbench('#task/original', { pending: {
    ...pendingInfo, ready: false, input_error: '原件已变化，请重新提交。',
    paper_content: '正文中的拟合公式。', polishing_requirements: '只改排版。',
  } })
  await new Promise(resolve => setImmediate(resolve))
  assert.match(page.text(), /原件已变化，请重新提交。/)
  assert.doesNotMatch(page.text(), /正文中的拟合公式|只改排版|待润色正文|润色要求/)
  assert.equal(page.nodes('input').filter(n => n.props.type === 'file').length, 0)
  assert.ok(page.nodes('button').find(n => page.text(n).includes('启动原任务'))?.props.disabled)
  assert.equal(page.sockets.length, 0)
  page.app.unmount()
})

test('missing provider key or changed endpoint keeps a saved task from starting', async () => {
  for (const [info, message] of [
    [{ missing_credentials: ['DEEPSEEK_API_KEY'] }, /DEEPSEEK_API_KEY/],
    [{ model_config_changed: true }, /配置已变化/],
  ] as const) {
    const page = workbench('#task/original', {
      pending: { ...pendingInfo, destinations: ['api.deepseek.com'], ...info },
    })
    await new Promise(resolve => setImmediate(resolve))
    assert.match(page.text(), message)
    assert.match(page.text(), /api\.deepseek\.com/)
    assert.ok(page.nodes('button').find(n => page.text(n).includes('启动原任务'))?.props.disabled)
    assert.equal(page.sockets.length, 0)
    page.app.unmount()
  }
})

test('unpriced tasks explain the missing rate before enabling dispatch', async () => {
  const page = workbench('#task/original', { pending: pendingInfo,
    budget: { ...quotedBudget, rate_cny_per_million: null, conservative_cny: null } })
  await new Promise(resolve => setImmediate(resolve))
  assert.match(page.text(), /MODEL_RATE_CNY_PER_MILLION/)
  assert.ok(page.nodes('button').find(n => page.text(n).includes('启动原任务'))?.props.disabled)
  assert.equal(page.sockets.length, 0)
  page.app.unmount()
})

test('unsettled calls require explicit manual reconciliation without automatic resubmission', async () => {
  const page = workbench('#task/original', { failed: true, budget: {
    ...quotedBudget, calls_total: 2, known_tokens: 100, charged_tokens: 2300, unknown_usage_calls: 1,
    unsettled: { number: 2, reserved_tokens: 2200, model: 'deepseek/deepseek-flash', started_at: '2026-12-14T04:10:00Z' },
  } })
  await new Promise(resolve => setImmediate(resolve))
  assert.match(page.text(), /用量未知/)
  assert.match(page.text(), /2,200/)
  assert.equal(page.sockets.length, 0)
  const input = page.nodes('input').find(n => n.props.inputmode === 'numeric')
  assert.ok(input)
  const settle = () => page.nodes('button').find(n => page.text(n).includes('确认补记'))!
  assert.ok(settle().props.disabled)
  input.props['onUpdate:modelValue']('-1')
  await nextTick()
  assert.ok(settle().props.disabled)
  input.props['onUpdate:modelValue']('300')
  await nextTick()
  await page.click('确认补记')
  assert.deepEqual(page.requests, [{ url: '/api/tasks/original/usage/reconcile', body: { number: 2, total_tokens: 300 } }])
  assert.match(page.text(), /用户补记.*300/)
  assert.match(page.text(), /合计 400 tokens/)
  assert.match(page.text(), /任务失败/)
  assert.doesNotMatch(page.text(), /确认补记/)
  assert.equal(page.sockets.length, 0)
  assert.ok(!page.nodes('button').find(n => page.text(n).includes('按原件重新建模'))!.props.disabled)
  page.app.unmount()
})

test('history highlights unresolved usage, refreshes after stopping and distinguishes offline runs', async () => {
  let stopped = false
  const page = mount(async (path, init) => {
    if (init?.method === 'DELETE' && path === '/api/tasks/running') {
      stopped = true
      return Response.json({})
    }
    assert.equal(path, '/api/history')
    return Response.json({ tasks: [
      { task_id: 'running', task_type: 'guidance', needs_reconciliation: stopped, status: stopped ? 'cancelled' : 'running',
        can_delete: false, can_stop: !stopped },
      { task_id: 'example', task_type: 'guidance', status: 'completed', offline_example: 'pails', can_delete: false },
    ] })
  }, 'HistoryView.vue', { confirm: () => true })
  await new Promise(resolve => setImmediate(resolve))
  await page.click('停止任务')
  assert.ok(stopped)
  assert.match(page.text(), /已取消/)
  assert.match(page.text(), /打开项目.*核对账单/)
  assert.doesNotMatch(page.text(), /删除项目|停止任务/)
  assert.match(page.text(), /离线示例/)
  page.app.unmount()
})

test('an unstarted task waits for a deliberate click and starts only the original task once', async () => {
  const page = workbench('#task/original', { pending: { ...pendingInfo } })
  await new Promise(resolve => setImmediate(resolve))
  assert.match(page.text(), /尚未启动/)
  assert.match(page.text(), /有界整数题面/)
  assert.match(page.text(), /limit.csv/)
  assert.match(page.text(), /计费/)
  assert.equal(page.timers.size, 0)
  assert.equal(page.sockets.length, 0)
  const launch = page.action('启动原任务')
  await Promise.all([launch(), launch()])
  assert.equal(page.requests.length, 0)
  assert.equal(page.sockets.length, 1)
  assert.match(page.sockets[0].url, /\/ws\/original$/)
  page.app.unmount()
})

test('a failed connection before the server starts returns to an explicit start action', async () => {
  const page = workbench('', { pending: { ...pendingInfo, offline_example: 'integer' } })
  await page.click('回放整数规划')
  page.sockets[0].onclose()
  await new Promise(resolve => setImmediate(resolve))
  assert.match(page.text(), /启动原任务/)
  assert.match(page.text(), /离线示例/)
  assert.equal(page.sockets.length, 1)
  assert.equal(page.timers.size, 0)
  page.app.unmount()
})

test('a refused start keeps the saved task usable and does not mark the submission failed', async () => {
  const page = workbench('#task/original', { pending: { ...pendingInfo } })
  await new Promise(resolve => setImmediate(resolve))
  await page.click('启动原任务')
  page.sockets[0].onmessage({ data: JSON.stringify({
    type: 'error', data: { task_id: 'original', status: 'failed', error_code: 'START_FAILED',
      error_message: '无法保存执行记录，任务未启动。' },
  }) })
  await new Promise(resolve => setImmediate(resolve))
  assert.match(page.text(), /无法保存执行记录/)
  assert.match(page.text(), /启动原任务/)
  assert.doesNotMatch(page.text(), /任务失败/)
  assert.equal(page.timers.size, 0)
  page.app.unmount()
})

test('interrupted uploads retain the task and request the missing file before starting', async () => {
  const missing = { filename: 'limit.csv', purpose: 'supplementary_data' }
  const options: any = { ...guided(), pending: { ...pendingInfo, files: [], ready: false, missing_uploads: [missing] },
    failUpload: true }
  const page = workbench('', options)
  page.nodes('textarea')[0].props['onUpdate:modelValue']('有界整数题面')
  await page.upload(new File(['x,y'], 'limit.csv'))
  await page.click('查看方案')
  assert.deepEqual(page.requests[0].body.expected_uploads, [missing])
  assert.match(page.text(), /文件未上传完整/)
  assert.match(page.text(), /limit.csv/)
  assert.equal(page.sockets.length, 0)
  assert.doesNotMatch(page.text(), /启动原任务|确认并计算/)
  options.failUpload = false
  await page.upload(new File(['x,y'], 'wrong.csv'))
  assert.equal(page.requests.length, 2)
  assert.match(page.text(), /请选择.*limit.csv/)
  options.pending = { ...pendingInfo }
  await page.upload(new File(['x,y'], 'limit.csv'))
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(page.requests.length, 3)
  assert.equal(page.requests[2].url, '/api/tasks/original/upload')
  assert.equal(page.requests[2].body.get('purpose'), 'supplementary_data')
  assert.equal(page.sockets.length, 0)
  assert.match(page.text(), /确认并计算/)
  assert.equal(page.sockets.length, 0)
  page.app.unmount()
})

test('normal uploads require confirmation of which document is the primary question', async () => {
  const page = workbench()
  await page.upload(new File(['A'], 'A.txt'), new File(['B'], 'B.txt'))
  assert.match(page.text(), /主原件/)
  assert.ok(page.nodes('button').find(node => page.text(node).includes('查看方案'))?.props.disabled)
  const choice = page.nodes('input').find(node => node.props.type === 'radio' && node.props.value === 'A.txt')
  assert.ok(choice)
  choice.props.onChange()
  await nextTick()
  await page.click('查看方案')
  assert.equal(page.requests[0].body.task_type, 'guidance')
  assert.equal(page.requests[0].body.offline_example, undefined)
  assert.deepEqual(page.requests[0].body.expected_uploads, [
    { filename: 'A.txt', purpose: 'question_source' }, { filename: 'B.txt', purpose: 'supplementary_data' },
  ])
  assert.deepEqual(page.requests.slice(1).map(r => [r.body.get('file').name, r.body.get('purpose')]), [
    ['A.txt', 'question_source'], ['B.txt', 'supplementary_data'],
  ])
  page.app.unmount()
})

test('failed preview prevents submitting a new version', async () => {
  const page = workbench('', { invalidWorkbook: true })
  await page.click('补件演练')
  await page.finish('original', 'blocked')
  await page.upload(new File(['invalid'], 'observations.xlsx'))
  assert.match(page.text(), /工作表缺少 x1/)
  assert.ok(page.nodes('button').find(n => page.text(n).includes('补充数据并重新建模'))?.props.disabled)
  assert.equal(page.sockets.length, 1)
  page.app.unmount()
})

test('a regular task can be remodeled in history without using the polish workflow', async () => {
  const page = workbench()
  await page.click('项目')
  await page.click('结果与补件')
  assert.match(page.text(), /约束缺少上限/)
  const question = '新题面含工时上限 12'
  page.nodes('textarea')[0].props['onUpdate:modelValue'](question)
  await nextTick()
  await page.click('补充数据并重新建模')
  assert.deepEqual(page.requests, [{ url: '/api/tasks/regular/remodel', body: { question } }])
  page.app.unmount()
})

test('a terminal task reached after disconnect is recovered without opening a new socket', async () => {
  const page = workbench()
  await page.click('回放整数规划')
  page.sockets[0].onclose()
  await new Promise(resolve => setImmediate(resolve))
  assert.match(page.text(), /流程已结束/)
  assert.equal(page.sockets.length, 1)
  assert.equal(page.requests.length, 1)
  page.app.unmount()
})

test('rejected message replay after disconnect stops polling and withdraws old results', async () => {
  const options = { staleMessages: false }
  const page = workbench('', options)
  await page.click('回放整数规划')
  assert.equal(page.timers.size, 1)
  options.staleMessages = true
  page.sockets[0].onclose()
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(page.timers.size, 0)
  assert.match(page.text(), /交付材料待复核.*重新核验/)
  assert.doesNotMatch(page.text(), /同步原任务|停止任务|报告审计通过|下载 MD|下载工作区/)
  assert.equal(page.sockets.length, 1)
  assert.equal(page.requests.length, 1)
  page.app.unmount()
})

test('a replay conflict prevents restoring answers from a different endpoint', async () => {
  for (const options of [{ staleMessages: true }, { staleHistory: true }]) {
    const page = workbench('#task/child', options)
    await new Promise(resolve => setImmediate(resolve))
    assert.match(page.text(), /交付材料待复核.*重新核验/)
    assert.doesNotMatch(page.text(), /拟合公式|下载 MD|下载工作区|三层验证通过/)
    options.staleHistory = options.staleMessages = false
    await page.click('重新读取')
    assert.match(page.text(), /拟合公式 y = 3.0000909091/)
    assert.doesNotMatch(page.text(), /交付材料待复核/)
    assert.equal(page.sockets.length, 0)
    assert.equal(page.requests.length, 0)
    page.app.unmount()
  }
})

test('a socket replay conflict also stops polling without issuing a new request', async () => {
  const page = workbench()
  await page.click('回放整数规划')
  page.sockets[0].onmessage({ data: JSON.stringify({
    type: 'error', data: { error_code: 'publication_invalid', status: 'failed', task_id: 'original' },
  }) })
  await new Promise(resolve => setImmediate(resolve))
  assert.match(page.text(), /交付材料待复核.*重新核验/)
  assert.doesNotMatch(page.text(), /任务失败|报告审计通过|下载 MD|下载工作区/)
  assert.equal(page.timers.size, 0)
  assert.equal(page.requests.length, 1)
  assert.equal(page.sockets.length, 1)
  page.app.unmount()
})

test('a stop request racing with completion never relabels finished work as cancelled', async () => {
  for (const finished of [false, true]) {
    const page = workbench('', { finished })
    await page.click('回放整数规划')
    await page.click('停止任务')
    assert.match(page.text(), finished ? /流程已结束/ : /任务已停止/)
    page.app.unmount()
  }
})

test('a changed publication hides download actions and requests new verification', async () => {
  const page = workbench('#task/child', { invalid: true })
  await new Promise(resolve => setImmediate(resolve))
  assert.match(page.text(), /重新核验/)
  assert.doesNotMatch(page.text(), /下载 MD|下载工作区|三层验证通过/)
  page.app.unmount()
})

test('the ZIP download shows its external digest', async () => {
  const page = workbench('#task/child')
  await new Promise(resolve => setImmediate(resolve))
  await page.click('下载工作区 ZIP')
  assert.deepEqual(page.downloads, ['child-workspace.zip'])
  assert.ok(page.text().includes('a'.repeat(64)))
  page.app.unmount()
})

test('history displays only the verified report and withdraws a stale publication', async () => {
  for (const invalid of [false, true]) {
    const page = workbench('', { invalid })
    assert.equal(page.loadedModules.has('marked-katex-extension'), false)
    await page.click('项目')
    await page.click('查看方案')
    assert.equal(page.loadedModules.has('marked-katex-extension'), true)
    if (invalid) {
      assert.match(page.text(), /重新核验/)
      assert.doesNotMatch(page.text(), /下载工作区|在线润色文字/)
    } else {
      const html = page.nodes('div').find(node => node.props.innerHTML)?.props.innerHTML
      assert.match(html, /verified report/)
      assert.doesNotMatch(html, /unverified draft/)
      await page.click('下载工作区 ZIP')
      assert.deepEqual(page.downloads, ['regular-workspace.zip'])
    }
    page.app.unmount()
  }
})

test('paper view explains a rejected history context before requesting markdown', async () => {
  const page = workbench('', { staleHistory: true })
  await page.click('项目')
  await page.click('查看方案')
  assert.match(page.text(), /重新核验/)
  assert.doesNotMatch(page.text(), /任务不存在|下载工作区|在线润色文字/)
  page.app.unmount()
})

test('a closed socket keeps tracking the same running task and explains recovery', async () => {
  const page = workbench('', { running: true })
  await page.click('回放整数规划')
  page.sockets[0].onclose()
  await new Promise(resolve => setImmediate(resolve))
  assert.match(page.text(), /同步原任务进度/)
  assert.equal(page.requests.length, 1)
  assert.equal(page.sockets.length, 1)
  page.app.unmount()
})


test('wording revision opens the exact edited Markdown and downloads the source workspace', async () => {
  const page = workbench('#task/child', { revision: 'blocked', budget: { ...quotedBudget, calls_total: 2, known_tokens: 246 } })
  await new Promise(resolve => setImmediate(resolve))
  assert.match(page.text(), /文字修订完成/)
  assert.match(page.text(), /原任务.*已阻断/)
  assert.match(page.text(), /未重新验证数学结论/)
  assert.ok(page.nodes('a').some(node => node.props.href === '#task/original'))
  assert.ok(page.nodes('a').some(node => node.props.href === '/output/child/res.md'))
  assert.ok(!page.nodes('a').some(node => node.props.href === '/api/tasks/child/workspace.zip'))
  await page.click('下载原任务复算包')
  assert.deepEqual(page.downloads, ['original-workspace.zip'])
  await page.click('查看修订稿')
  assert.match(page.text(), /原任务.*已阻断/)
  assert.ok(page.text().includes('e'.repeat(64)))
  assert.match(page.text(), /原建模任务/)
  assert.doesNotMatch(page.text(), /在线润色文字|提交在线润色/)
  page.app.unmount()
})

test('history never offers a workspace for a child or an unavailable revision', async () => {
  for (const withdrawn of [false, true]) {
    const page = workbench('', { revision: 'partial', withdrawn })
    await page.click('项目')
    assert.ok(!page.nodes('a').some(node => node.props.href === '/api/tasks/child/workspace.zip'))
    if (withdrawn) {
      assert.match(page.text(), /待复核/)
      assert.doesNotMatch(page.text(), /查看修订稿|下载原任务复算包|在线润色文字/)
    } else {
      assert.match(page.text(), /文字修订/)
      await page.click('下载原任务复算包')
      assert.deepEqual(page.downloads, ['original-workspace.zip'])
      await page.click('查看修订稿')
      assert.match(page.text(), /原任务.*部分/)
    }
    page.app.unmount()
  }
})

test('archived document links never start, upload or poll even with stale pending data', async () => {
  for (const options of [{ revision: 'completed' }, { archivedKind: 'writing' as const },
                         { archivedKind: 'polish' as const }, { archivedKind: 'writing' as const, archiveRunning: true }]) {
    const page = workbench('#task/child', {
      ...options, budget: quotedBudget, pending: {
        ready: !!options.revision, paper_content: '待润色正文', files: [], missing_uploads: [], needs_source: !options.revision,
      },
    })
    await new Promise(resolve => setImmediate(resolve))
    assert.match(page.text(), /历史文稿只读/)
    if (options.revision) assert.ok(page.nodes('a').some(n => n.props.href === '#task/original'))
    assert.doesNotMatch(page.text(), /在线润色|启动原任务|补传|待润色正文|计费|停止任务/)
    assert.equal(page.nodes('input').filter(n => n.props.type === 'file').length, 0)
    assert.equal(page.sockets.length + page.timers.size + page.requests.length, 0)
    await page.click('返回历史')
    assert.match(page.text(), /只读/)
    assert.doesNotMatch(page.text(), /等待中|运行中|删除项目|停止任务|结果与补件/)
    page.app.unmount()
  }
})

test('past writing and polish results remain readable without computational or editing actions', async () => {
  for (const archivedKind of ['writing', 'polish'] as const) {
    const page = workbench('', { archivedKind })
    await page.click('项目')
    assert.match(page.text(), /只读/)
    assert.doesNotMatch(page.text(), /删除项目|结果与补件|下载工作区|自动建模/)
    await page.click('查看文稿')
    assert.match(page.text(), /文稿预览/)
    assert.doesNotMatch(page.text(), /下载工作区|结果与补件/)
    page.app.unmount()
    const link = workbench('#task/child', { archivedKind })
    await new Promise(resolve => setImmediate(resolve))
    assert.ok(link.nodes('a').some(n => n.props.href === '/output/child/res.md'))
    assert.doesNotMatch(link.text(), /下载工作区|结果与补件|补充数据并重新建模/)
    assert.equal(link.sockets.length + link.timers.size + link.requests.length, 0)
    link.app.unmount()
  }
})

test('legacy writing records with a verified guidance report keep downloads without remodel actions', async () => {
  const page = workbench('', { archivedKind: 'writing', archivedReport: true })
  await page.click('项目')
  assert.match(page.text(), /只读/)
  assert.doesNotMatch(page.text(), /删除项目|结果与补件/)
  await page.click('下载工作区')
  assert.deepEqual(page.downloads, ['child-workspace.zip'])
  page.app.unmount()
  const html = await chat('writing', {
    status: 'completed', primary_artifact_type: 'guidance', markdown_path: 'guidance.md', work_dir: 'demo',
  })
  assert.match(html, /下载工作区 ZIP/)
  assert.doesNotMatch(html, /补充数据并重新建模/)
})

test('the archive preview and download agree on the chosen document version', async () => {
  const page = mount(async url => {
    assert.equal(url, '/api/history/old')
    return Response.json({ primary_artifact_type: 'paper', paper_version: 2, paper: '第一稿', latest_paper: '第二稿' })
  }, 'PaperView.vue', {}, { taskId: 'old' })
  await new Promise(resolve => setImmediate(resolve))
  const preview = () => page.nodes('div').find(n => n.props.class === 'paper-content markdown-body')?.props.innerHTML
  assert.match(preview(), /第二稿/)
  assert.ok(page.nodes('a').some(n => n.props.href === '/output/old/res_v2.md'))
  const selector = page.nodes('select')[0]
  selector.props['onUpdate:modelValue'](1)
  await selector.props.onChange()
  await new Promise(resolve => setImmediate(resolve))
  assert.match(preview(), /第一稿/)
  assert.ok(page.nodes('a').some(n => n.props.href === '/output/old/res.md'))
  assert.equal(page.nodes('span').filter(n => n.props.class === 'version-badge').length, 0)
  page.app.unmount()
})

test('ordinary polish has no computational workspace', async () => {
  const html = await chat('polish', { status: 'completed', paper_path: 'res.md', work_dir: 'results' })
  assert.doesNotMatch(html, /workspace\.zip|下载工作区 ZIP/)
})


const modelDraft = {
  kind: 'integer', variables: ['x', 'y'], objective: 'x + 10y', sense: 'maximize',
  constraints: ['x + 7y <= 17.5', 'x <= 3.5'],
}

function guided(draft: any = modelDraft): any {
  return {
    pending: { ...pendingInfo, missing_credentials: ['DEEPSEEK_API_KEY'] },
    budget: { ...quotedBudget, max_calls: 1 },
    sheet: {
      source_digest: 'c'.repeat(64), version: 0, confirmed: false, locked: false,
      question: '按原件填写模型', draft, suggestion: draft, origin: 'local', tables: [],
      ai: { available: false, status: 'unused', reason: '未设置密钥', model: 'deepseek/deepseek-flash',
        destination: 'https://api.deepseek.com', reserved_tokens: 9000, reserved_cny: '0.072' },
    },
  }
}

test('one default input starts local review, with editable examples separate from fixed replays', async () => {
  const options = guided()
  const page = workbench('', options)
  assert.equal(page.nodes('textarea').length, 1)
  assert.ok(!page.nodes('select').length)
  assert.doesNotMatch(page.text(), /工作流模式|当前 Agent|01分析/)
  assert.doesNotMatch(page.text(), /自动建模|文档润色|开始润色/)
  page.nodes('textarea')[0].props['onUpdate:modelValue']('自定义题面')
  await nextTick()
  await page.click('查看方案')
  assert.equal(page.requests[0].body.review_requests, 4)
  assert.equal(page.requests[0].body.modeling_mode, 'guided')
  assert.equal(page.requests[0].body.question, '自定义题面')
  assert.equal(page.sockets.length, 0)
  assert.match(page.text(), /按原件填写模型/)
  assert.doesNotMatch(page.text(), /启动原任务|已保存，尚未启动/)
  assert.ok(page.nodes('button').some(n => page.text(n).includes('确认并计算') && !n.props.disabled))
  assert.ok(page.nodes('details').some(n => !n.props.open && page.text(n).includes('AI')))
  page.app.unmount()
})

test('editable examples always create guided tasks with their own source and never send a private draft', async () => {
  for (const label of ['试算整数规划', '试算一元回归']) {
    const page = workbench('', guided())
    page.nodes('textarea')[0].props['onUpdate:modelValue']('private draft')
    const run = page.action(label)
    await Promise.all([run(), run()])
    await new Promise(resolve => setImmediate(resolve))
    const request = page.requests[0].body
    assert.equal(request.modeling_mode, 'guided')
    assert.ok(!request.question.includes('private draft') && request.question.length > 20)
    assert.equal(page.sockets.length, 0)
    if (label.includes('回归')) {
      assert.match(request.question, /observations.xlsx/)
      assert.equal(page.requests.length, 2)
      assert.equal(page.requests[1].body.get('file').name, 'observations.xlsx')
    } else {
      assert.equal(page.requests.length, 1)
      assert.match(request.question, /17.5/)
    }
    page.app.unmount()
  }
})

test('pending sheet saves edits without execution then double confirm submits once and uses the saved version', async () => {
  const options = guided()
  const page = workbench('#task/original', options)
  await new Promise(resolve => setImmediate(resolve))
  const constraint = page.nodes('input').find(n => n.props['aria-label'] === '约束 2')
  assert.ok(constraint)
  constraint.props['onUpdate:modelValue']('x <= 2')
  await nextTick()
  await page.click('保存草稿')
  assert.deepEqual(page.requests[0].body.draft.constraints, ['x + 7y <= 17.5', 'x <= 2'])
  assert.equal(page.sockets.length, 0)
  const start = page.action('确认并计算')
  await Promise.all([start(), start()])
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(page.requests.length, 2)
  assert.deepEqual(page.requests[1], {
    url: '/api/tasks/original/model-sheet/confirm',
    body: { source_digest: 'c'.repeat(64), version: 1, confirm: true, draft: page.requests[0].body.draft },
  })
  assert.equal(page.sockets.length, 1)
  page.app.unmount()
})

test('bad objective stays editable and a locked version can reopen without starting a job', async () => {
  const options = guided()
  options.sheet.confirmed = options.sheet.locked = true
  options.badDraft = true
  const page = workbench('#task/original', options)
  await new Promise(resolve => setImmediate(resolve))
  assert.match(page.text(), /开始计算/)
  assert.equal(page.sockets.length, 0)
  await page.click('返回编辑')
  assert.ok(page.requests[0].url.endsWith('/edit'))
  await page.click('确认并计算')
  assert.equal(page.sockets.length, 0)
  assert.match(page.text(), /目标函数需要线性表达式/)
  page.app.unmount()
})

test('an optional paid suggestion needs explicit consent and does not replace manual work or start a socket', async () => {
  const options = guided()
  options.pending.missing_credentials = []
  options.sheet.ai.available = true
  const page = workbench('#task/original', options)
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(page.requests.length, 0)
  for (const term of ['api.deepseek.com', '0.072', '列名', '1 次']) assert.ok(page.text().includes(term), term)
  await page.click('确认发送')
  assert.ok(page.requests[0].url.endsWith('/suggest'))
  assert.deepEqual(page.requests[0].body, { source_digest: 'c'.repeat(64), confirm: true, version: 0 })
  assert.match(page.text(), /4x \+ y/)
  await page.click('采用建议')
  await page.click('保存草稿')
  assert.equal(page.requests.at(-1)!.body.draft.objective, '4x + y')
  assert.equal(page.sockets.length, 0)
  page.app.unmount()
})

test('table preview and swapping predictor and response affect the confirmed calculation', async () => {
  const options = guided({ kind: 'regression', filename: 'cars.csv', sheet: '', x: 'speed', y: 'dist' })
  options.sheet.tables = [{ filename: 'cars.csv', sheet: '', columns: ['speed', 'dist'], count: 50, preview: [['4', '21']] }]
  const page = workbench('#task/original', options)
  await new Promise(resolve => setImmediate(resolve))
  assert.match(page.text(), /50/)
  assert.ok(page.nodes('td').some(n => page.text(n) === '21'))
  await page.click('交换')
  await page.click('确认并计算')
  assert.equal(page.requests[0].body.draft.x, 'dist')
  assert.equal(page.requests[0].body.draft.y, 'speed')
  assert.equal(page.sockets.length, 1)
  page.app.unmount()
})

test('published answer precedes details and adjusting conditions opens a linked unstarted draft', async () => {
  const page = workbench('#task/original', { guidedResult: {
    question: '原始题面', answers: ['x = 2，y = 2，目标值 = 22', '余量为 0'], missing: [],
    confirmation: { origin: 'local', edited: true, note: '仅适用于确认条件', draft: modelDraft, suggestion: modelDraft },
  } })
  await new Promise(resolve => setImmediate(resolve))
  assert.match(page.text(), /目标值 = 22/)
  assert.match(page.text(), /仅适用于确认条件/)
  assert.ok(page.nodes('details').some(n => !n.props.open && page.text(n).includes('计算过程')))
  assert.ok(page.nodes('details').some(n => !n.props.open && page.text(n).includes('x + 10y')))
  await page.click('调整条件重算')
  assert.deepEqual(page.requests, [{ url: '/api/tasks/original/remodel', body: {} }])
  assert.equal(page.sockets.length, 0)
  page.app.unmount()
})


test('history distinguishes guided drafts and keeps secondary destructive actions folded', async () => {
  const page = mount(async () => Response.json({ tasks: [
    { task_id: 'sample', status: 'pending', task_type: 'guidance', modeling_mode: 'guided',
      question: '未确认的题面', can_delete: true },
  ] }), 'HistoryView.vue')
  await new Promise(resolve => setImmediate(resolve))
  assert.match(page.text(), /确认建模/)
  assert.match(page.text(), /继续核对/)
  assert.ok(page.nodes('details').some(n => !n.props.open && page.text(n).includes('删除项目')))
  page.app.unmount()
})


test('adding data on the review screen binds the upload to the current draft and keeps it pending', async () => {
  const options = guided({ kind: 'regression', filename: '', sheet: '', x: '', y: '' })
  const page = workbench('#task/original', options)
  await new Promise(resolve => setImmediate(resolve))
  options.sheet = {
    ...options.sheet, source_digest: 'd'.repeat(64), version: 1,
    tables: [{ filename: 'data.csv', sheet: '', columns: ['a', 'b'], count: 2, preview: [['1', '2']] }],
    draft: { kind: 'regression', filename: 'data.csv', sheet: '', x: '', y: '' },
  }
  await page.upload(new File(['a,b\n1,2\n2,4'], 'data.csv'))
  assert.equal(page.requests.length, 1)
  const { url, body } = page.requests[0]
  assert.ok(url.endsWith('/upload'))
  assert.equal(body.get('purpose'), 'supplementary_data')
  assert.deepEqual(JSON.parse(body.get('sheet_revision')), { version: 0, source_digest: 'c'.repeat(64) })
  assert.equal(page.sockets.length, 0)
  assert.match(page.text(), /请选择自变量和响应变量/)
  const axis = (label: string) => page.nodes('select').find(n => n.props['aria-label'] === label)!
  axis('自变量').props['onUpdate:modelValue']('a')
  axis('响应变量').props['onUpdate:modelValue']('a')
  await nextTick()
  assert.match(page.text(), /请选择两个不同的列/)
  assert.ok(page.nodes('button').find(n => page.text(n).includes('确认并计算'))!.props.disabled)
  axis('响应变量').props['onUpdate:modelValue']('b')
  await nextTick()
  assert.doesNotMatch(page.text(), /请选择两个不同的列/)
  await page.click('确认并计算')
  assert.equal(page.requests.at(-1)!.body.version, 1)
  assert.equal(page.requests.at(-1)!.body.source_digest, 'd'.repeat(64))
  page.app.unmount()
})

test('unresolved inputs explain why local calculation is unavailable', async () => {
  for (const [draft, explanation] of [
    [{ ...modelDraft, variables: [] }, '请填写决策变量'],
    [{ ...modelDraft, sense: '' }, '请选择最大化或最小化'],
    [{ ...modelDraft, objective: '' }, '请填写目标函数'],
    [{ ...modelDraft, constraints: ['x <= 2', '  '] }, '请填写或删除空白约束'],
  ] as const) {
    const page = workbench('#task/original', guided(draft))
    await new Promise(resolve => setImmediate(resolve))
    assert.ok(page.text().includes(explanation), explanation)
    assert.ok(page.nodes('button').find(n => page.text(n).includes('确认并计算'))!.props.disabled)
    page.app.unmount()
  }
})

test('a dropped or duplicate file cannot silently disappear from a guided submission', async () => {
  for (const name of ['表格.xls', 'ORIGINAL.txt', 'a#1.csv']) {
    const page = workbench('', guided())
    await page.upload(new File(['original'], 'original.txt'), new File(['other'], name))
    assert.ok(page.text().includes(name))
    assert.ok(page.nodes('button').find(n => page.text(n).includes('查看方案'))!.props.disabled)
    assert.equal(page.requests.length, 0)
    await page.click('只用现有材料')
    await page.click('查看方案')
    assert.deepEqual(page.requests[0].body.expected_uploads, [{ filename: 'original.txt', purpose: 'question_source' }])
    assert.equal(page.requests[1].body.get('file').name, 'original.txt')
    assert.equal(page.requests.length, 2)
    page.app.unmount()
  }
})


test('unparsed requirements appear beside the model before a decision without blocking edits', async () => {
  const options = guided()
  options.sheet.review_notes = ['x < 3', '预算另有上限']
  const page = workbench('#task/original', options)
  await new Promise(resolve => setImmediate(resolve))
  const note = page.nodes('aside').find(n => page.text(n).includes('x < 3'))
  assert.ok(note && page.text(note).includes('预算另有上限'))
  assert.ok(page.text().indexOf('x < 3') < page.text().indexOf('确认并计算'))
  await page.click('添加约束')
  assert.equal(page.requests.length, 0)
  assert.equal(page.sockets.length, 0)
  assert.ok(page.nodes('input').some(n => n.props['aria-label'] === '约束 3' && !n.props.disabled))
  page.app.unmount()
})

const stockRow = '约束 3 · x + y <= 4'
const stockDraft = { ...modelDraft, constraints: [...modelDraft.constraints, 'x + y <= 4'] }
const stockCheck = {
  id: 3, source: '每件耗原料一份，库存只剩四份', field: 'unknown', expected: '', current: '',
  status: 'pending', allowed: [stockRow],
}
const reviewed = {
  key: 'd'.repeat(64), targets: [stockRow], hint: '',
  items: [{ id: 1, source: '最大化 x + 10y', field: 'objective', expected: '最大化 x + 10y',
    current: '最大化 x + 10y', status: 'matched', allowed: [] }, stockCheck],
}

function stockOptions() {
  const options = guided(stockDraft)
  options.sheet.review = reviewed
  options.sheet.resolutions = []
  return options
}

test('a missing clause needs a specific link before save, restore and confirmation', async () => {
  const options = stockOptions()
  const page = workbench('#task/original', options)
  await new Promise(resolve => setImmediate(resolve))
  assert.ok(page.nodes('details').some(n => !n.props.open && page.text(n).includes('最大化 x + 10y')))
  assert.match(page.text(), /库存只剩四份/)
  const calculate = () => page.nodes('button').find(n => page.text(n).includes('确认并计算'))!
  assert.ok(calculate().props.disabled && !page.sockets.length)
  const select = page.nodes('select').find(n => n.props['aria-label'] === '原文 3 的处理方式')!
  assert.ok(select && page.text(select).includes(stockRow))
  select.props.onChange({ target: { value: stockRow } })
  await nextTick()
  assert.ok(!calculate().props.disabled)
  await page.click('保存草稿')
  const resolutions = [{ key: reviewed.key, id: 3, action: 'link', target: stockRow }]
  assert.deepEqual(page.requests[0].body.resolutions, resolutions)
  assert.equal(page.sockets.length, 0)
  page.app.unmount()
  const next = workbench('#task/original', options)
  await new Promise(resolve => setImmediate(resolve))
  await next.click('确认并计算')
  assert.deepEqual(next.requests[0].body.resolutions, resolutions)
  assert.equal(next.sockets.length, 1)
  next.app.unmount()
})

test('excluding a requirement needs a non-blank reason which is kept out of the model', async () => {
  const options = stockOptions()
  const page = workbench('#task/original', options)
  await new Promise(resolve => setImmediate(resolve))
  const select = page.nodes('select').find(n => n.props['aria-label'] === '原文 3 的处理方式')!
  select.props.onChange({ target: { value: 'exclude' } })
  await nextTick()
  const reason = page.nodes('input').find(n => n.props['aria-label'] === '原文 3 不纳入的理由')!
  reason.props.onInput({ target: { value: '    ' } })
  await nextTick()
  assert.ok(page.nodes('button').find(n => page.text(n).includes('确认并计算'))!.props.disabled)
  reason.props.onInput({ target: { value: '试算补货后的情形' } })
  await nextTick()
  await page.click('确认并计算')
  assert.deepEqual(page.requests[0].body.resolutions, [{ key: reviewed.key, id: 3, action: 'exclude', reason: '试算补货后的情形' }])
  assert.deepEqual(page.requests[0].body.draft, stockDraft)
  page.app.unmount()
})

test('edits invalidate links and a late preview cannot unlock a different draft', async () => {
  let first!: (value: Response) => void
  const previous = new Promise<Response>(resolve => { first = resolve })
  const options = stockOptions()
  options.sheet.resolutions = [{ key: reviewed.key, id: 3, action: 'link', target: stockRow }]
  options.preview = async (draft: any) => draft.constraints[2].endsWith('5') ? previous : Response.json({
    ...reviewed, key: 'f'.repeat(64), items: [{ ...stockCheck, allowed: ['约束 3 · x + y <= 6'] }],
  })
  const page = workbench('#task/original', options)
  await new Promise(resolve => setImmediate(resolve))
  const change = page.nodes('input').find(n => n.props['aria-label'] === '约束 3')!.props['onUpdate:modelValue']
  change('x + y <= 5')
  await new Promise(resolve => setImmediate(resolve))
  assert.ok(page.nodes('button').find(n => page.text(n).includes('确认并计算'))!.props.disabled)
  change('x + y <= 6')
  await new Promise(resolve => setImmediate(resolve))
  first(Response.json({ ...reviewed, items: [] }))
  await new Promise(resolve => setImmediate(resolve))
  assert.ok(page.requests.length === 2 && page.requests.every(entry => entry.url.endsWith('/review')))
  assert.match(page.text(), /约束 3 · x \+ y <= 6/)
  assert.ok(page.nodes('button').find(n => page.text(n).includes('确认并计算'))!.props.disabled)
  assert.equal(page.sockets.length, 0)
  page.app.unmount()
})

test('the scope message precedes empty fields, and a published exclusion stays visible', async () => {
  const options = guided({ ...modelDraft, variables: [], objective: '', constraints: [] })
  const hint = '多问次序优化不能用单个模型完整回答'
  options.sheet.review = { ...reviewed, hint, items: [] }
  const page = workbench('#task/original', options)
  await new Promise(resolve => setImmediate(resolve))
  assert.ok(page.text().includes(hint) && page.text().indexOf(hint) < page.text().indexOf('决策变量'))
  page.app.unmount()
  const result = workbench('#task/original', { messages: [{
    type: 'result', data: { task_id: 'original', status: 'completed', task_type: 'guidance', audit_status: 'PASS',
      verification_layers: { execution_verified: 'passed', evidence_supported: 'passed', model_adequate: 'passed' } },
  }], guidedResult: {
    question: '原始题面', answers: ['目标值 = 23'], missing: [],
    confirmation: { origin: 'local', edited: false, note: '结果只适用于确认条件', draft: modelDraft,
      suggestion: modelDraft, review: reviewed, resolutions: [
        { id: 3, key: reviewed.key, action: 'exclude', reason: '假设另有补货' },
      ] },
  } })
  await new Promise(resolve => setImmediate(resolve))
  assert.match(result.text(), /未纳入/)
  assert.match(result.text(), /库存只剩四份/)
  assert.match(result.text(), /假设另有补货/)
  assert.match(result.text(), /确认模型已通过核验/)
  assert.doesNotMatch(result.text(), /三层验证通过/)
  assert.ok(result.text().indexOf('目标值 = 23') < result.text().indexOf('假设另有补货'))
  assert.ok(!result.nodes('select').some(n => n.props['aria-label'] === '原文 3 的处理方式'))
  result.app.unmount()
})

const road = { kind: 'route', filename: 'roads.csv', sheet: '', tail: '起点', head: '终点',
  weight: '时间', capacity: '容量', start: 'A', end: 'D', unit: '分钟' }
function planned() {
  const option = guided(road)
  option.budget.max_calls = 4
  Object.assign(option.sheet, {
    tables: [{ filename: 'roads.csv', sheet: '', columns: ['起点', '终点', '时间', '距离', '容量'],
      count: 4, preview: [['A', 'B', '2', '4', '10']] }],
    plan: { key: 'd'.repeat(64), origin: 'local', ready: true, draft: road,
      understanding: '从 A 到 D 找到最快路线', method: 'Dijkstra 最短路', scope: '累计时间最少',
      steps: ['逐行建图'], approaches: ['按边数', '按权重'], checks: ['独立复算'],
      assumptions: ['容量不限制选路'], questions: [] },
  })
  return option
}

function reviewPage() {
  const { plan } = planned().sheet
  return {
    question: '从 A 到 D', answers: ['A → B → D，4 分钟'], missing: [], plan,
    confirmation: { edited: false, draft: road, suggestion: road, origin: 'local' },
    route: { path: ['A', 'B', 'D'], filename: 'roads.csv', unit: '分钟', total: 4, legs: [
      { from: 'A', to: 'B', row: 2, weight: 2 }, { from: 'B', to: 'D', row: 3, weight: 2 }] },
    result_review: { key: 'e'.repeat(64), status: 'pending', origin: 'local', feedback: '',
      order: ['answer', 'method', 'calculation', 'verification', 'limits'],
      facts: { answer: 'A → B → D，4 分钟', method: '逐行读取并建图', calculation: '逐段相加',
        verification: 'Bellman-Ford 独立复算', limits: '边权固定' } },
  }
}

const settle = () => new Promise(resolve => setImmediate(resolve))
async function fill(page: ReturnType<typeof workbench>, label: string, value: string) {
  const area = page.nodes('textarea').find(n => n.props['aria-label'] === label)
  assert.ok(area, label)
  area.props['onUpdate:modelValue'](value)
  await nextTick()
}

test('one new flow creates an editable route example with only its own source, stopped before execution', async () => {
  const page = workbench('', planned())
  page.nodes('textarea')[0].props['onUpdate:modelValue']('do not send')
  await page.click('试算最短路')
  assert.equal(page.requests.length, 2)
  const created = page.requests[0].body
  assert.equal(created.task_type, 'guidance')
  assert.equal(created.modeling_mode, 'guided')
  assert.equal(created.review_requests, 4)
  assert.doesNotMatch(JSON.stringify(created), /do not send/)
  const file = page.requests[1].body.get('file')
  assert.equal(file.name, 'roads.csv')
  assert.match(await file.text(), /A,C,4,1,10/)
  for (const phrase of ['最快路线', 'Dijkstra', '累计时间最少', '逐行建图', '独立复算', '容量不限制选路']) {
    assert.ok(page.text().includes(phrase), phrase)
  }
  assert.doesNotMatch(page.text(), /AI 辅助填写/)
  assert.equal(page.sockets.length, 0)
  page.app.unmount()
})

test('a local amendment is saved without running and only its new plan can be confirmed', async () => {
  const page = workbench('#task/original', planned())
  await settle()
  const change = '改按距离，单位为公里'
  await fill(page, '方案修改意见', change)
  const confirm = () => page.nodes('button').find(n => page.text(n).includes('确认并计算'))!
  assert.ok(confirm().props.disabled)
  await page.click('本地修改')
  assert.equal(page.requests[0].body.feedback, change)
  assert.match(page.text(), /累计距离最少/)
  assert.equal(page.sockets.length, 0)
  const start = page.action('确认并计算')
  await Promise.all([start(), start()])
  await settle()
  assert.equal(page.requests[1].body.plan_key, 'a'.repeat(64))
  assert.equal(page.requests[1].body.draft.weight, '距离')
  assert.equal(page.requests[1].body.version, 1)
  assert.equal(page.sockets.length, 1)
  page.app.unmount()
})

test('edits require a fresh plan before confirmation and invalidate any old disclosure', async () => {
  const page = workbench('#task/original', planned())
  await settle()
  await page.click('请 AI 拟方案')
  assert.match(page.text(), /api.deepseek.com/)
  assert.match(page.text(), /测试发送范围/)
  assert.equal(page.requests.length, 1)
  assert.match(page.requests[0].url, /plan\/preview$/)
  await fill(page, '方案修改意见', '只看时间')
  assert.doesNotMatch(page.text(), /确认发送/)
  await page.click('请 AI 拟方案')
  await page.click('确认发送')
  assert.equal(page.requests[2].body.confirm, true)
  assert.equal(page.requests[2].body.feedback, '只看时间')
  assert.equal(page.requests[2].body.request_key, 'b'.repeat(64))
  assert.equal(page.sockets.length, 0)
  assert.match(page.text(), /模拟模型方案/)
  const end = page.nodes('input').find(n => n.props['aria-label'] === '终点节点')!
  end.props['onUpdate:modelValue']('C')
  await nextTick()
  assert.ok(page.nodes('button').find(n => page.text(n).includes('确认并计算'))!.props.disabled)
  await page.click('保存草稿')
  assert.equal(page.requests[3].body.draft.end, 'C')
  assert.equal(page.sockets.length, 0)
  page.app.unmount()
})

test('an exploratory idea can be discussed without spilling into a default executable model', async () => {
  const option = planned()
  Object.assign(option.sheet.plan, { ready: false, origin: 'ai', draft: null, scope: '只讨论',
    method: '离散事件仿真', reason: '仅供讨论', questions: ['到达率已知吗？'] })
  const page = workbench('#task/original', option)
  await settle()
  assert.match(page.text(), /离散事件仿真/)
  assert.match(page.text(), /到达率已知吗/)
  assert.ok(!page.nodes('button').some(n => page.text(n).includes('确认并计算') && !n.props.disabled))
  assert.ok(page.nodes('button').some(n => page.text(n).includes('请 AI 拟方案')))
  assert.equal(page.requests.length, 0)
  page.app.unmount()
})

test('AI explanation requires a separate preview, only accepted records get a review download', async () => {
  const page = workbench('#task/original', { guidedResult: reviewPage() })
  await settle()
  for (const phrase of ['待复核', '4 分钟', '第 2 行', 'Bellman-Ford', '边权固定']) assert.ok(page.text().includes(phrase), phrase)
  assert.doesNotMatch(page.text(), /调整条件重算|下载复核记录/)
  assert.ok(page.nodes('a').some(n => n.props.href === '/api/tasks/original/calculation.md?key=' + reviewPage().result_review.key))
  await page.click('请 AI 解读')
  assert.equal(page.requests.length, 1)
  assert.match(page.requests[0].url, /result-review\/explain\/preview$/)
  await page.click('确认发送')
  assert.match(page.text(), /AI 解读.*未核验/)
  assert.match(page.text(), /考察权重稳定性/)
  await fill(page, '复核意见', '核对了原表')
  await page.click('采纳结果')
  assert.equal(page.requests[2].body.action, 'accept')
  assert.equal(page.requests[2].body.key, 'f'.repeat(64))
  assert.equal(page.requests[2].body.feedback, '核对了原表')
  assert.ok(page.nodes('a').some(n => n.props.href === '/api/tasks/original/review.md'))
  assert.ok(page.nodes('a').some(n => n.props.href === '/api/tasks/original/calculation.md?key=' + 'f'.repeat(64)))
  assert.match(page.text(), /已采纳/)
  assert.doesNotMatch(page.text(), /退回改方案/)
  assert.equal(page.sockets.length, 0)
  page.app.unmount()
})

test('return requires feedback, creates one linked pending plan and never starts execution', async () => {
  const page = workbench('#task/original', { guidedResult: reviewPage() })
  await settle()
  assert.ok(page.nodes('button').find(n => page.text(n).includes('退回改方案'))?.props.disabled)
  await fill(page, '复核意见', '改按距离，单位为公里')
  const submit = page.action('退回改方案')
  await Promise.all([submit(), submit()])
  await settle()
  assert.equal(page.requests.length, 1)
  assert.equal(page.requests[0].body.action, 'return')
  assert.equal(page.requests[0].body.confirm, true)
  assert.match(page.text(), /改按距离，单位为公里/)
  assert.match(page.text(), /确认并计算/)
  assert.equal(page.sockets.length, 0)
  page.app.unmount()
})

test('history displays both human decisions and outstanding reviews without offering new paper writing', async () => {
  const page = mount(async () => Response.json({ tasks: ['pending', 'returned', 'accepted'].map(review_status => ({
    task_id: review_status, review_status, status: 'completed', has_paper: true,
    task_type: 'guidance', modeling_mode: 'guided', question: '题面',
  })) }), 'HistoryView.vue')
  await settle()
  for (const phrase of ['待复核', '已退回', '已采纳']) assert.ok(page.text().includes(phrase), phrase)
  assert.doesNotMatch(page.text(), /在线润色|结果与补件/)
  page.app.unmount()
})

test('an interrupted explanation after calculation still offers usage reconciliation', async () => {
  const page = workbench('#task/original', { guidedResult: reviewPage(), budget: {
    ...quotedBudget, calls_total: 2, known_tokens: 100, charged_tokens: 2300, unknown_usage_calls: 1,
    unsettled: { number: 2, reserved_tokens: 2200, model: 'deepseek/deepseek-flash', started_at: '2026-12-14T04:10:00Z' },
  } })
  await settle()
  assert.match(page.text(), /确认补记/)
  assert.match(page.text(), /4 分钟/)
  assert.ok(page.nodes('button').find(n => page.text(n).includes('请 AI 解读'))?.props.disabled)
  assert.equal(page.requests.length, 0)
  page.app.unmount()
})

test('a changed publication during a human decision withdraws the previous answer', async () => {
  const page = workbench('#task/original', { guidedResult: reviewPage(), invalidReview: true })
  await settle()
  assert.match(page.text(), /4 分钟/)
  await page.click('采纳结果')
  assert.match(page.text(), /请重新核验/)
  assert.doesNotMatch(page.text(), /4 分钟|下载复核记录|采纳结果|下载工作区 ZIP/)
  page.app.unmount()
})


test('the review editor stays open while typing the last exclusion reason', async () => {
  const options = planned()
  options.sheet.review = { ...reviewed, items: [{ ...stockCheck, allowed: [], source: '必须经过 C' }] }
  const page = workbench('#task/original', options)
  await settle()
  const editor = () => page.nodes('details').find(n => n.props['aria-label'] === '计算条件')!
  assert.ok(editor().props.open)
  const select = page.nodes('select').find(n => n.props['aria-label'] === '原文 3 的处理方式')!
  select.props.onChange({ target: { value: 'exclude' } })
  await nextTick()
  const input = page.nodes('input').find(n => n.props['aria-label'] === '原文 3 不纳入的理由')!
  for (const value of ['仅', '仅测试基本路线']) {
    input.props.onInput({ target: { value } })
    await nextTick()
    assert.ok(editor().props.open, 'do not close the focused editor')
  }
  assert.equal(page.sockets.length, 0)
  page.app.unmount()
})

test('reviewing the outbound request prevents acting on the previous plan or interpretation', async () => {
  for (const stage of ['plan', 'result']) {
    const plan = stage === 'plan'
    const page = workbench('#task/original', plan ? planned() : { guidedResult: reviewPage() })
    await settle()
    const action = () => page.nodes('button').find(n => page.text(n).includes(plan ? '确认并计算' : '采纳结果'))!
    assert.ok(!action().props.disabled)
    await page.click(plan ? '请 AI 拟方案' : '请 AI 解读')
    assert.ok(action().props.disabled)
    assert.equal(page.requests.length, 1)
    await page.click('取消')
    assert.ok(!action().props.disabled)
    assert.equal(page.requests.length, 1)
    assert.equal(page.sockets.length, 0)
    page.app.unmount()
  }
})

test('the same returned feedback is only shown once after it has taken effect', async () => {
  const options = planned()
  options.sheet.version = 1
  options.sheet.return_feedback = options.sheet.plan.feedback = '改按距离，单位为公里'
  options.budget.calls_total = 1
  const page = workbench('#task/original', options)
  await settle()
  assert.equal(page.text().split('改按距离，单位为公里').length, 2)
  assert.doesNotMatch(page.text(), /未调用 AI/)
  page.app.unmount()
})

const formula = { kind: 'formula', filename: 'test.csv', sheet: '', x: 't', y: 'y',
  equations: '基值@1=2+0.5*t\n变化=a+b*t+c*max(t-k,0)', grid: '1:3', bounds: 'b>=0', points: '1,2' }
const formulaReview = { key: '1'.repeat(64), hint: '', targets: ['本版全部公式及取值条件'],
  items: [{ ...stockCheck, id: 1, source: '按给定公式分解。', field: 'formula', allowed: ['本版全部公式及取值条件'] }] }
const seriesTable = { filename: 'test.csv', sheet: '', columns: ['t', 'y'], count: 5, preview: [['0','3']] }
function formulas() {
  const options = planned()
  Object.assign(options.sheet, {
    draft: formula, suggestion: formula, origin: 'ai', tables: [seriesTable], review: formulaReview,
    plan: { ...options.sheet.plan, draft: formula, origin: 'ai', method: '联合拟合', scope: formula.equations },
  })
  return options
}

test('formula demo saves only the editable example and its CSV without execution or model traffic', async () => {
  const page = workbench('', formulas())
  page.nodes('textarea')[0].props['onUpdate:modelValue']('不要使用私有内容')
  await page.click('试算分段公式')
  assert.equal(page.requests.length, 3)
  const [create, upload, saved] = page.requests
  assert.equal(create.body.modeling_mode, 'guided')
  assert.doesNotMatch(JSON.stringify(create.body), /私有/)
  assert.equal(saved.body.draft.kind, 'formula')
  assert.equal(saved.body.draft.filename, upload.body.get('file').name)
  assert.match(saved.body.draft.equations, /max\(t-k,0\)/)
  assert.match(saved.url, /model-sheet$/)
  assert.equal(saved.body.confirm, undefined)
  assert.equal(page.sockets.length, 0)
  page.app.unmount()
})

test('formula editor offers local checks, clear delay semantics and preserves formulas on a new sheet', async () => {
  const option = planned()
  option.sheet.review = { ...formulaReview, items: [] }
  option.sheet.tables = [seriesTable]
  option.preview = async (draft: any) => Response.json({ ...formulaReview,
    formula_preview: { ready: false, reason: '待估参数只能线性出现', scope: draft.equations } })
  const page = workbench('#task/original', option)
  await settle()
  await page.click('填写公式')
  assert.match(page.text(), /分量.*延迟/)
  assert.doesNotMatch(page.text(), /带截距的直线|拟合带截距直线/)
  const set = (tag: string, label: string, value: string) => {
    const input = page.nodes(tag).find(n => n.props['aria-label'] === label)
    assert.ok(input, label)
    input.props['onUpdate:modelValue'](value)
  }
  set('select', '自变量', 't')
  set('select', '响应变量', 'y')
  set('input', '候选参数 k', '1:3')
  set('input', '系数边界', 'a>=0')
  set('input', '取值点', '1,2')
  await fill(page, '分量公式', '曲线=a*b*t')
  await settle()
  assert.match(page.text(), /待估参数只能线性出现/)
  assert.ok(page.nodes('button').find(n => page.text(n).includes('确认并计算'))?.props.disabled)
  assert.equal(page.requests.at(-1)?.body.draft.x, 't')
  await page.click('交换')
  await settle()
  assert.equal(page.requests.at(-1)?.body.draft.x, 'y')
  page.nodes('select').find(n => n.props.id === 'source-table')!.props.onChange({ target: { value: '-1' } })
  await settle()
  assert.deepEqual(page.requests.at(-1)?.body.draft, { ...formula, x: '', y: '', filename: '',
    equations: '曲线=a*b*t', bounds: 'a>=0' })
  assert.ok(page.requests.every(r => r.url.endsWith('/review')))
  assert.equal(page.sockets.length, 0)
  page.app.unmount()
})

test('formula proposals from AI require explicit human mapping and the current plan key', async () => {
  const page = workbench('#task/original', formulas())
  await settle()
  assert.match(page.text(), /AI 提议/)
  assert.doesNotMatch(page.text(), /带截距/)
  assert.ok(page.nodes('textarea').find(n => n.props['aria-label'] === '分量公式'))
  const start = page.nodes('button').find(n => page.text(n).includes('确认并计算'))!
  assert.ok(start.props.disabled)
  const select = page.nodes('select').find(n => n.props['aria-label'] === '原文 1 的处理方式')!
  select.props.onChange({ target: { value: formulaReview.targets[0] } })
  await nextTick()
  await page.click('确认并计算')
  assert.deepEqual(page.requests[0].body.draft, formula)
  assert.equal(page.requests[0].body.plan_key, 'd'.repeat(64))
  assert.equal(page.requests[0].body.resolutions[0].target, formulaReview.targets[0])
  assert.equal(page.sockets.length, 1)
  page.app.unmount()
})

test('a saved formula can be restored without silently switching to the original linear model', async () => {
  const option = formulas()
  const line = { kind: 'regression', filename: 'test.csv', sheet: '', x: 't', y: 'y' }
  Object.assign(option.sheet, { origin: 'local', suggestion: line })
  option.sheet.plan.origin = 'local'
  const page = workbench('#task/original', option)
  await settle()
  assert.doesNotMatch(page.text(), /恢复本地建议/)
  assert.match(page.text(), /已保存的公式/)
  await fill(page, '分量公式', '临时=3*t')
  await settle()
  await page.click('恢复已保存的公式')
  assert.ok(page.nodes('textarea').find(n => n.props['aria-label'] === '分量公式'))
  assert.match(page.text(), /项目已保存/)
  assert.equal(page.sockets.length, 0)
  page.app.unmount()
})

test('a discussion-only reply leaves an explicit route back to the editable formula without confirming it', async () => {
  const option = formulas()
  Object.assign(option.sheet.plan, { draft: null, questions: ['还要比较什么？'], ready: false })
  const page = workbench('#task/original', option)
  await settle()
  assert.match(page.text(), /保留了上次的公式/)
  assert.ok(page.nodes('details').find(n => n.props['aria-label'] === '计算条件')?.props.open)
  assert.ok(page.nodes('button').find(n => page.text(n).includes('确认并计算'))?.props.disabled)
  await page.click('按保留的公式更新方案')
  assert.equal(page.requests.length, 1)
  assert.deepEqual(page.requests[0].body.draft, formula)
  assert.ok(page.requests[0].url.endsWith('/model-sheet'))
  assert.equal(page.requests[0].body.confirm, undefined)
  assert.equal(page.sockets.length, 0)
  page.app.unmount()
})

test('returned formulas keep the note visible without treating it as a new unsent model request', async () => {
  const option = formulas()
  Object.assign(option.sheet, { version: 0, return_feedback: '复核第三秒' })
  option.preview = async () => Response.json(formulaReview)
  const page = workbench('#task/original', option)
  await settle()
  assert.match(page.text(), /上版退回意见.*复核第三秒/)
  assert.doesNotMatch(page.text(), /修改意见尚未应用|草稿未保存/)
  const points = page.nodes('input').find(n => n.props['aria-label'] === '取值点')!
  points.props['onUpdate:modelValue']('1,3')
  await settle()
  page.nodes('select').find(n => n.props['aria-label'] === '原文 1 的处理方式')!
    .props.onChange({target: {value: formulaReview.targets[0]}})
  await nextTick()
  await page.click('保存草稿')
  await settle()
  assert.match(page.text(), /上版退回意见.*复核第三秒/)
  assert.equal(page.requests.length, 2)
  assert.equal(page.sockets.length, 0)
  assert.ok(!page.nodes('button').find(n => page.text(n).includes('确认并计算'))?.props.disabled)
  await page.click('确认并计算')
  assert.equal(page.requests.at(-1)?.body.draft.points, '1,3')
  assert.equal(page.sockets.length, 1)
  page.app.unmount()
})

test('formula review preserves verified numbers, separates delayed and source values, and shows all candidates', async () => {
  const result = reviewPage() as any
  delete result.route
  result.confirmation = { draft: formula, suggestion: formula, edited: false, note: '以标定值为条件' }
  result.plan = formulas().sheet.plan
  result.formula = {
    kind: 'additive_formula', parameters: { a: 1, b: 1, c: -2 }, selected: 2, rank: 3,
    scores: [{ k: 1, rmse: 0.301 }, { k: 2, rmse: 1e-14 }, { k: 3, rmse: 0.302 }],
    x: [0, 1, 2, 3, 4], observed: [2.5, 4, 5.5, 5, 4.5], predicted: [2.5, 4, 5.5, 5, 4.5],
    residuals: [0, 0, 0, 0, -2e-14], components: { 基值: [1.5, 2, 2.5, 3, 3.5], 变化: [1,2,3,2,1] },
    points: [{ x: 1, values: { 基值: 2.5, 变化: 2 } }, { x: 2, values: { 基值: 3, 变化: 3 } }],
    metrics: { rmse: 1.2345678912345e-14, mae: 4e-15, max_abs_residual: 2e-14 }, baseline_metrics: { rmse: 1.05 },
  }
  Object.assign(result.result_review.facts, { answer: 'k = 2', method: '从原表重建', calculation: formula.equations,
    verification: '全部候选均复算', limits: '无法证明分量是真值' })
  const page = workbench('#task/original', { guidedResult: result })
  await settle()
  const find = (label: string) => page.nodes('table').find(n => n.props['aria-label'] === label)!
  assert.ok(find('逐行复算'), 'every observation must be available for review')
  assert.match(page.text(find('逐行复算')), /1\.5.*-2e-14/)
  assert.match(page.text(find('分量原时刻取值')), /2\.5/)
  assert.match(page.text(find('候选误差')), /0\.301.*1e-14.*0\.302/)
  assert.match(page.text(), /下载逐行数据 CSV/)
  assert.match(page.text(), /按延迟|延迟后/)
  assert.match(page.text(), /b>=0/)
  const rmse = page.nodes('dd').find(n => n.props.title === '1.2345678912345e-14')!
  assert.equal(page.text(rmse), '1.23457e-14')
  await page.click('残差')
  assert.match(page.text(), /-2e-14/)
  assert.ok(page.nodes('span').some(n => n.props.title === '-1e-14' && page.text(n) === '-1e-14'))
  assert.doesNotMatch(page.text(), /带截距/)
  assert.equal(page.requests.length, 0)
  page.app.unmount()
})

const numpy = { kind: 'numpy', filename: 'power.csv', sheet: '',
  bindings: [{ name: 't', column: '时间' }, { name: 'u', column: '电压' }, { name: 'i', column: '电流' }],
  code: 'power = u*i\nenergy_J = np.trapezoid(power,t)', outputs: ['energy_J'] }
const numpyReview = { key: '2'.repeat(64), hint: '', targets: ['本版科学计算步骤和输出'],
  items: [{ ...stockCheck, id: 1, source: '求电能。', field: 'numpy', allowed: ['本版科学计算步骤和输出'] }] }
function numericPlan() {
  const option = planned()
  Object.assign(option.sheet, {
    draft: numpy, suggestion: numpy, tables: [{ filename: numpy.filename, sheet: '', columns: ['时间', '电压', '电流'],
      count: 4, preview: [['0', '2', '1']] }], review: numpyReview,
    plan: { ...option.sheet.plan, draft: numpy, method: '分段积分', scope: numpy.code },
  })
  return option
}

test('NumPy example creates an editable three-column review, never an implicit model call', async () => {
  const page = workbench('', numericPlan())
  page.nodes('textarea')[0].props['onUpdate:modelValue']('不要发送私有数据')
  await page.click('用 NumPy 算电能')
  assert.equal(page.requests.length, 3)
  const [created, upload, saved] = page.requests
  assert.doesNotMatch(created.body.question, /私有/)
  const file = upload.body.get('file')
  assert.match(await file.text(), /时间,电压,电流/)
  assert.equal(saved.body.draft.kind, 'numpy')
  assert.equal(saved.body.draft.filename, file.name)
  assert.equal(saved.body.draft.bindings.length, 3)
  assert.match(saved.body.draft.code, /np.trapezoid\(/)
  assert.equal(saved.body.confirm, undefined)
  assert.equal(page.sockets.length, 0)
  page.app.unmount()
})

test('NumPy editor maps columns and clears their association on source change, leaving steps editable', async () => {
  const option = numericPlan()
  option.preview = async () => Response.json({ ...numpyReview, science_preview: {
    ready: false, reason: '变量还未绑定', scope: '' } })
  const page = workbench('#task/original', option)
  await settle()
  assert.doesNotMatch(page.text(), /带截距|一元线性回归|拟合直线/)
  const editor = page.nodes('details').find(n => n.props['aria-label'] === '计算条件')!
  assert.equal(editor.props.open, false)
  assert.doesNotMatch(page.text(editor), /求电能。/)
  assert.ok(page.nodes('select').some(n => n.props['aria-label'] === '原文 1 的处理方式'))
  assert.match(page.text(), /np\.trapezoid/)
  assert.ok(page.nodes('select').find(n => n.props['aria-label'] === '原始列 3'))
  await page.click('添加变量')
  const alias = page.nodes('input').find(n => n.props['aria-label'] === '变量名 4')
  assert.ok(alias)
  alias.props['onUpdate:modelValue']('x')
  await fill(page, 'Python 数值步骤', numpy.code+'\nr = np.mean(x)')
  await settle()
  assert.match(page.text(), /变量还未绑定/)
  const output = page.nodes('input').find(n => n.props['aria-label'] === '报告变量')!
  output.props.onInput({ target: { value: 'energy_J， r' } })
  await settle()
  assert.deepEqual(page.requests.at(-1)?.body.draft.outputs, ['energy_J', 'r'])
  assert.ok(page.nodes('button').find(n => page.text(n).includes('确认并计算'))!.props.disabled)
  page.nodes('select').find(n => n.props.id === 'source-table')!.props.onChange({ target: { value: '-1' } })
  await settle()
  const last = page.requests.at(-1)?.body.draft
  assert.ok(last.code.includes('np.mean(x)'))
  assert.deepEqual(last.bindings.map((b: any) => b.column), ['', '', '', ''])
  assert.ok(page.requests.every(r => r.url.endsWith('/review')))
  page.app.unmount()
})

test('a native tool run requires human mapping, an exact preview and one explicit paid approval', async () => {
  const page = workbench('#task/original', numericPlan())
  await settle()
  const find = (text: string) => page.nodes('button').find(n => page.text(n).includes(text))!
  assert.ok(find('让 AI 调用工具').props.disabled)
  page.nodes('select').find(n => n.props['aria-label'] === '原文 1 的处理方式')!.props.onChange({
    target: { value: numpyReview.targets[0] } })
  await nextTick()
  await page.click('让 AI 调用工具')
  assert.ok(find('确认并计算').props.disabled)
  assert.ok(find('请 AI 拟方案').props.disabled)
  assert.match(page.text(), /run_python_plan/)
  assert.match(page.text(), /按批准顺序执行/)
  assert.match(page.text(), /0.04 元/)
  assert.equal(page.requests.length, 1)
  assert.match(page.requests[0].url, /execute\/preview$/)
  assert.equal(page.requests[0].body.confirm, undefined)
  assert.equal(page.requests[0].body.resolutions[0].target, numpyReview.targets[0])
  assert.deepEqual(page.requests[0].body.draft, numpy)
  assert.equal(page.requests[0].body.plan_key, 'd'.repeat(64))
  assert.equal(page.sockets.length, 0)
  const start = page.action('确认发送并计算')
  await Promise.all([start(), start()])
  await settle()
  assert.equal(page.requests.length, 2)
  assert.match(page.requests[1].url, /model-sheet\/execute$/)
  assert.deepEqual(page.requests[1].body, { ...page.requests[0].body, confirm: true, request_key: 'b'.repeat(64) })
  assert.equal(page.sockets.length, 1)
  page.app.unmount()
})

test('an edited or rejected tool approval does not start a paid or local computation', async () => {
  const options = planned()
  options.badDraft = true
  const page = workbench('#task/original', options)
  await settle()
  await page.click('让 AI 调用工具')
  await fill(page, '方案修改意见', '换成距离')
  assert.doesNotMatch(page.text(), /确认发送并计算/)
  await fill(page, '方案修改意见', '')
  await page.click('让 AI 调用工具')
  await page.click('确认发送并计算')
  assert.match(page.text(), /未收到有效的工具授权/)
  assert.equal(page.sockets.length, 0)
  assert.equal(page.requests.length, 3)
  page.app.unmount()
})

test('approved tool execution remains visibly billable after reload and can be revoked before starting', async () => {
  const options = planned()
  Object.assign(options.sheet, { agent_execution: true, confirmed: true, locked: true })
  const page = workbench('#task/original', options)
  await settle()
  assert.match(page.text(), /启动后.*计费/)
  assert.match(page.text(), /启动已授权的工具调用/)
  assert.equal(page.sockets.length, 0)
  await page.click('返回编辑')
  assert.doesNotMatch(page.text(), /启动已授权/)
  assert.equal(page.sockets.length, 0)
  page.app.unmount()
})

test('scientific results expose the real operator receipt, traceable vectors and CSV without a new request', async () => {
  const result: any = reviewPage()
  delete result.route
  result.confirmation = { draft: numpy, suggestion: numpy, edited: false, note: '原表积分' }
  result.plan = numericPlan().sheet.plan
  result.science = { kind: 'numpy_steps', columns: { t: [0, 1, 3, 6], u: [2, 4, 3, 2], i: [1, 1, 2, 2] },
    steps: [{ name: 'power', expression: 'u*i', inputs: ['u', 'i'], value: [2, 4, 6, 4] },
      { name: 'energy_J', expression: 'np.trapezoid(power,t)', inputs: ['power', 't'], value: 28 }],
    outputs: ['energy_J'] }
  result.tool_call = { name: 'run_python_plan', model: 'deepseek/deepseek-flash', status: 'passed', number: 2,
    arguments: { operators: ['data.read_excel_table', 'science.numpy_steps'] }, versions: ['3.0.0', '1.0.0'],
    nodes: ['read', 'calculate'], execution_sha256: '1'.repeat(64), total_tokens: 264 }
  Object.assign(result.result_review.facts, { answer: 'energy_J = 28', calculation: numpy.code })
  const page = workbench('#task/original', { guidedResult: result })
  await settle()
  assert.match(page.text(), /run_python_plan/)
  assert.match(page.text(), /science.numpy_steps/)
  assert.match(page.text(), /264 tokens/)
  assert.match(page.text(), /下载计算报告 MD/)
  assert.match(page.text(), /下载技术明细 MD/)
  assert.match(page.text(), /下载计算明细 CSV/)
  const trace = page.nodes('table').find(n => n.props['aria-label'] === '科学计算明细')
  assert.ok(trace)
  assert.match(page.text(trace), /power.*6/)
  assert.match(page.text(), /energy_J.*28/)
  assert.doesNotMatch(page.text(), /带截距/)
  assert.equal(page.requests.length, 0)
  page.app.unmount()
})
