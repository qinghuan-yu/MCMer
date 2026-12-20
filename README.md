# MCMer 数学建模工作台 · 实验版

面向数学建模竞赛和实际建模需求，AI 可以解释题意、比较方案、根据反馈修订，再解读经工具核算的结果。**你决定算什么，复核结果，自己写论文。** 新项目统一走一条流程。旧任务可以从「项目」回看和导出。

**两分钟试用，无需密钥。** 启动后点 **试算最短路 → 确认并计算**。原题按时间找最快路线，应得到 **A → B → D，4 分钟**。在复核意见里写 `改按距离，单位为公里`，点 **退回改方案 → 本地修改**，检查权重改成距离后重新确认。新版应得到 **A → C → D，3 公里**。检查原表第 4、5 行后，可点 **采纳结果 → 下载复核记录 MD**。旧版保留原题和原结果。

**验证范围。** 方案可讨论多种方法。当前能实际计算的是有向最短路、小型非负整数线性规划和带截距的一元回归。工具按已确认条件求解与复算，无法判定一份方案涵盖了题目的全部要求。方法不支持或仍需澄清时，项目停在方案阶段。不会执行 AI 生成的程序。参见[真实路网试验和离线对照](#公开数据与复算)及[验收记录](docs/compute_first_guidance_plan.md)。

## 启动工作台

下面两种开发环境都从仓库根目录启动。**仅限可信的本机环境**，工作台没有用户登录隔离，会在本地保存原件、历史任务和网页配置的密钥。启动脚本和 Compose 默认只向本机开放端口。不要将这些端口、工作目录或配置文件公开。

### Docker Compose

已有版本在 Windows 主机的 Docker Desktop Linux 引擎验证过。这个实验版用 Windows 本地进程验收。若使用容器，请先启动 Docker 引擎，再在 PowerShell 运行。

```powershell
if (!(Test-Path backend/.env.dev)) { Copy-Item backend/.env.example backend/.env.dev }
docker compose up -d --build --wait
```

镜像包含 Python、Node.js 和锁定版本的 DeepSeek Harness 组件。Compose 同时启动前端、后端和 Redis。进入 [工作台首页](http://127.0.0.1:5173)，后端健康状态可在 [健康检查](http://127.0.0.1:8000/health) 查看。用 `docker compose down` 停止服务。

如果已有程序占用上述端口，请在同一个 PowerShell 窗口指定空闲端口并重新启动。只更改本机端口，容器仍通过内部地址互连。

```powershell
$env:MCMER_BACKEND_PORT = '18753'
$env:MCMER_FRONTEND_PORT = '18754'
docker compose up -d --build --wait
docker compose ps
```

此时访问 [工作台](http://127.0.0.1:18754) 和 [后端健康检查](http://127.0.0.1:18753/health)。变量只在当前窗口有效。若希望跨窗口使用相同端口，可把这两项写入自己的环境文件，并在每条 Compose 命令中使用 `docker compose --env-file 文件名`。请勿将含密钥的文件提交到仓库。

### Windows 本地运行

已在同机独立目录安装 Python 3.11.9 和 3.12.14，配套 Node.js 24.11.1、npm 11.6.2 和 pnpm 10.33.2。先用 `python --version` 确认目标解释器，再在 PowerShell 运行。若装有多个 Python，可将首行的 `python` 换成目标解释器的完整路径。

```powershell
python -X utf8 -m venv .venv
.\.venv\Scripts\python.exe -X utf8 -m pip install --constraint backend/constraints.txt -e backend pytest jsonschema
.\.venv\Scripts\python.exe -m pip check
npm ci --ignore-scripts --prefix backend/dsh
pnpm --dir frontend install --frozen-lockfile --ignore-scripts
if (!(Test-Path backend/.env.dev)) { Copy-Item backend/.env.example backend/.env.dev }
$env:LITELLM_LOCAL_MODEL_COST_MAP = 'True'
.\start-dev.cmd
```

[版本约束](backend/constraints.txt)固定了 28 个直接运行依赖及 2 个测试依赖，间接依赖会随环境变化。前端与 Harness 使用各自的锁文件。未启用本地 Redis 时，服务会提示使用内存模式。请只运行一个后端进程。

启动脚本分别打开前后端终端。前端使用 5173 端口，本地后端使用 **8010** 端口，Vite 将页面请求转发到该端口。分别在两个终端按 Ctrl+C 即可停止。[工作台首页](http://127.0.0.1:5173) · [本地后端接口文档](http://127.0.0.1:8010/docs)

## 用自己的题目试算

1. 在 **新建** 中输入题面，或点 **添加附件** 上传 TXT、Markdown、DOCX 或有可提取文字的 PDF。多份题面中选一份主原件，另贴的文字会保留为补充要求。可一并上传 CSV 或 XLSX。
2. 点 **查看方案**，先看原文、题意理解、建议方法和本次计算范围。展开 **假设、备选方法与核验步骤** 比较思路。需要 AI 探索时，点 **请 AI 拟方案**，预览后自行决定是否发送。也可以直接审核本地草案。
3. 在修改意见中写明希望调整的假设或方法，再次请 AI 拟方案。也可以展开 **查看或修改计算条件** 手动编辑。手动改动后点 **保存草稿**，重新核对范围。遇到未覆盖的原文，先补齐模型并逐条关联。若仅试算部分条件，需要说明哪些要求被排除以及原因。
4. 点 **确认并计算** 才会启动本地工具。可以中途从 **项目 → 继续核对** 恢复。修改条件或更换原件后，需要重新核对原文。过期的审核记录不能用于计算。
5. 在 **答案与计算过程** 下核对结果、证据和适用范围。按需点 **请 AI 解读**。留下复核意见后可 **退回改方案** 或 **采纳结果**。退回会保留本版并新建关联版本，修改意见随新版本带入。采纳只记录你的判断，不会改写数值和计算包。

### 有向最短路

用[示例原表](backend/tests/fixtures/reviewed_route/roads.csv)和题面“在有向路网中，从 A 到 D 找出总时间最短的路径，时间单位为分钟。”即可复现首页的路网例题。若要尝试其他端点，可在修改意见中输入 `从 A 到 C`，点 **本地修改**。

- 每行一条有向边，2 至 200 条。指定起点列、终点列、权重列和容量列，以及两个不同的端点。容量供流量校验使用，不限制选路。
- 权重和容量应为静态非负数，最多 10 位整数、6 位小数，不能有公式、空行或缺失。按原值求和，填写新单位不会换算数值。表头有明确单位时需与所填单位一致。
- 求解器使用 Dijkstra 算法，从原表按行复算路径和权重，再用 Bellman-Ford 核对最短距离。并列时只给出一条最短路。限行、经停、收费上限等条件需要另行建模。

### 整数规划

试着粘贴以下文字，或使用[三变量整数规划示例](backend/tests/fixtures/independent_samples/cp_sat/question.txt)。

```text
a、b 均为非负整数。最小化 2a + 3b。
a + b >= 5
2a + b <= 12
b >= 2
```

确认后应得到 `a = 3，b = 2，目标值 = 12`。在 **计算过程** 中核对各条约束的回代值，在 **核验依据** 中核对最优性。

- 一个非零线性目标，最多 30 个变量、50 条约束，每个式子最多 600 字。变量名用英文字母、数字、下划线，不能以数字开头。变量均为非负整数。
- 每行一个线性式，右端为十进制数。可用 `<=`、`>=`、`=`、`≤`、`≥`。例如，整数条件 `a < 3` 可等价写成 `a <= 2`。不要用随意添加的上限代替原题条件。
- 需能推出每个变量的有限范围，候选点最多 10 万个，另受运算量限制。对于可精确缩放的小数目标，求解器按整数权重优化，将界换回原单位。复核使用原始系数，按十进制分数枚举。不能确认最优性时不发布数值答案。

### 试一次容易漏掉的库存限制

```text
变量 x 和 y 均为非负整数。目标是最大化 x + 10y。
可行解须同时满足 x + 7y ≤ 17.5 和 x ≤ 3.5。
x 和 y 分别为甲、乙两种产品的生产件数。
每生产一件产品消耗 1 份原料，现有原料共 4 份，生产期间不补货。
```

初稿只写出了两条不等式，这时不能直接计算。展开计算条件，点 **添加约束**，输入 `x + y <= 4`。将两种产品的说明关联到 **变量 · x、y**，将原料说明关联到 **约束 3 · x + y <= 4**。保存并刷新后仍应保留这两条选择。确认后得到 `x = 2，y = 2，目标值 = 22`。若只按最初的两条不等式计算，最优值会变成 23，所需原料超过库存。

把最后两句换成“x 和 y 的总和不能超过 4。”再试，草稿会直接写出总和限制。两种写法的数学结果相同，第一种需要人判断原料和产量的关系。显示“确认模型已通过核验”只说明所确认的模型通过数学核验，程序不能证明所有原文都已正确理解。

### 一元线性回归

点 **试算一元回归**。核对 `observations.xlsx` 中的 `x1` 和 `y1`，确认后应得到 `ŷ = 3.0000909091 + 0.5000909091 × x`。若想交换自变量和响应变量，写明复核意见后点 **退回改方案**，在计算条件中点 **交换**，保存并重新核对。两次拟合对应不同的问题。

- 用自己的数据时可一并提交[车辆题面](backend/tests/fixtures/independent_samples/cars/question.txt)和 [cars.csv](backend/tests/fixtures/independent_samples/cars/cars.csv)。先传题面也可以在核对页补表。选择表格和两个不同的原始列，检查前几行预览与总行数。
- CSV 使用 UTF-8。CSV 和 XLSX 均以首行为列名，最多 1,024 列，需有 2 至 1,000 对完整数值观测。所选列名须唯一，自变量要有变化。不要使用缺值或公式单元格。
- 读取所选两列的全部观测，用普通最小二乘拟合带截距直线。工作台另从原表复算系数和残差。结果只描述这组数据，不覆盖按条件筛行、加权、过原点拟合或预测。

### 何时会发送给 AI

每次点击 **请 AI 拟方案** 或 **请 AI 解读** 都先在本机生成预览。检查目标主机、数据、预留费用和剩余额度后，点 **确认发送并计费** 才会外发。可以直接取消。打开项目、浏览方案和本地计算无需密钥。

| 环节 | 除对应指令外，模型能看到的内容 |
|---|---|
| 拟方案 | 题面及补充文字，候选表的文件名、工作表名、列名和行数。首次无反馈时不发本地草案 |
| 修订 | 以上内容、前一版方案和本次意见。前一版方案可能包含你填写的公式、表名和列名 |
| 解读 | 已核验的答案、方法、计算过程、核验依据、适用范围和本次复核意见。其中可能有题目中的名称、行号与数值 |

方案请求不附整份数据表。请检查题面、表头、意见和结果本身是否含敏感信息。没有已支持的计算方式时，AI 可以提出其他思路和待澄清的问题。解读只能调整展示次序并补充说明和复核问题。**AI 的文字解释未经数学核验**，回复校验失败时保留之前的结果和已发生的用量，不自动重试。

### 既有离线示例

在 **离线示例与真题回放 → 入门练习** 里，可选择 **回放整数规划**、**回放一元回归** 或 **补件演练**。这些练习使用固定题面和建模动作，在本机实际运行求解、验证和导出。首页输入框中的材料不会随练习提交。

补件演练会先因缺少 `observations.xlsx` 而阻断。下载示例工作簿，选中后核对工作表、列名和预览，点 **补充数据并重新建模**。新项目应给出上述直线，上一版保留缺件记录。初次安装仍需下载依赖，`LITELLM_LOCAL_MODEL_COST_MAP=True` 可使用随包提供的价格表。

### 用公开材料复算

点 **离线示例与真题回放 → 公开真题**。三份材料都在本地重新计算。2026-12-14 用官方 DeepSeek Flash 首轮实测，**正式交付 0/3**，没有可用于估计已发布答案正确率的样本。27 次请求共 435,734 tokens，均有用量回执。按峰值分档估算约 1.13 元，全按最高单价估算约 3.49 元，账单以服务商为准。

| 公开材料和原回执 | 首轮阻断原因 | 修复后离线核算 |
|---|---|---|
| [USACO Milk Pails 第 4 组](backend/app/guidance/examples/public_cases/pails/live_receipt.json) | 把候选上界误当作无来源结论 | 回放原模型动作。38 个可行点，唯一最优为 (3, 1)，奶量 861 |
| [NIST Norris](backend/app/guidance/examples/public_cases/norris/live_receipt.json) | 未识别报告中的算子参数 | 回放原模型动作。36 行，截距约 −0.2623230738，斜率约 1.0021168180 |
| [1997 国赛 B 截断切割](backend/app/guidance/examples/public_cases/cutting/live_receipt.json) | 草稿假设关联无效，剩余预算不足，未交模 | 脚本补全并模拟审核。枚举 720 种切序，前三组最低费用为 374、437.5、540.5 元，e = 2.5 时三种切序同为 445 元 |

第二批独立授权的真实自动建模正式交付 **1/2**。[OR-Tools 三变量示例](backend/tests/fixtures/independent_samples/cp_sat/live_receipt.json)通过复算，[R cars 数据派生题](backend/tests/fixtures/independent_samples/cars/live_receipt.json)在提交模型前阻断。后来两题走确认建模，均可在不改本地草稿的情况下确认、求解和复算。这些试算不改写前两批实测成绩。两批额度均已关闭，已知样例和修复回放均不计入独立新题盲测。详见[逐题核对及验收判据](docs/compute_first_guidance_plan.md)。

## 配置在线模型

新项目的方案、修订和解读都使用 **拆题模型**，本实验版仅支持官方 `deepseek/deepseek-flash`。请在新建项目前完成配置。

1. 在 **设置 → DeepSeek 密钥** 填入密钥，点 **保存 API Key**。在 **方案与解读** 中查看当前拆题模型。若有 **选择 DeepSeek Flash** 按钮，点选后再点 **保存模型设置**。快捷选择只更改 `COORDINATOR_MODEL`。需要切换默认模型或旧项目配置时再展开下方设置。
2. 也可在启动前设置 `backend/.env.dev` 的 `DEEPSEEK_API_KEY` 和 `COORDINATOR_MODEL=deepseek/deepseek-flash`。模型优先级从高到低为网页专用模型、网页默认模型、环境专用模型、环境默认模型。网页配置保存在 `backend/.local/runtime_config.json`。请勿公开密钥或将配置提交到仓库。[环境配置示例](backend/.env.example) · [运行时配置示例](backend/runtime_config.example.json)
3. 若设置与项目创建时的模型或地址不符，请核对当前配置。缺少密钥或模型不支持时，仍可使用本地草案和计算。

网页新建项目最多 **4 次模型请求**。按[示例配置](backend/.env.example)，上限同时包括 250,000 tokens、累计模型请求时间 720 秒和估算费用 2 元，取更严格的配置。退回改方案沿用已发生的用量。系统按输入、完整输出上限和封装余量预留，收到回执后按实际 tokens 重计。官方 Flash 至少按每百万 tokens 8 元保守估算，实际扣费以服务商为准。用量未知会暂停请求，不能通过重复点击清零。

旧的自动建模和文档润色接口为已有项目保留，旧任务可能使用不同服务商、上限和外发范围。新建页面不再提供这两条入口。

## 确认建模接口

网页新建时指定 `task_type: "guidance"`、`modeling_mode: "guided"` 和 `review_requests: 4`。最后一项为请求次数上限，可设为 1 至 4，创建时不发出模型请求。旧客户端省略 `modeling_mode` 会进入 `automatic`，启动后可能调用在线服务。下例为本地可计算的项目。

```http
POST /api/tasks
Content-Type: application/json

{"task_type":"guidance","modeling_mode":"guided","review_requests":4,"question":"a、b 均为非负整数。最小化 2a + 3b。a + b >= 5。2a + b <= 12。b >= 2。"}
```

后续 HTTP 路径相对于 `/api/tasks/{task_id}`。保存、修改和确认均须带上次读取的 `version` 与 `source_digest`。用最新响应更新这两个字段。如果出现 409，请重新读取，核对原件和草稿后再操作。

| 操作 | 接口与字段 |
|---|---|
| 读取 | `GET /model-sheet` 返回原题、表格预览、`plan`、`draft`、版本、`review`、已保存的 `resolutions` 和退回意见 `return_feedback`。 |
| 核对 | `POST /model-sheet/review` 提交版本、原件摘要和 `draft`，返回当前模型的原文对照和可关联的内容，不保存、不启动。 |
| 保存 | `PUT /model-sheet` 提交版本、原件摘要、`draft` 和当前 `resolutions`，允许未填完的草稿。 |
| 核对页补表 | `POST /upload` 用 multipart 提交 `file`、`purpose=supplementary_data` 和 `sheet_revision`。最后一项是包含版本与摘要的 JSON 字符串。上传后重新读取。 |
| 本地修订 | `POST /model-sheet/plan/edit` 带版本、摘要和 `feedback`，支持明确的路网权重及单位或端点修改。 |
| 确认或解锁 | `POST /model-sheet/confirm` 带版本、摘要、已核对的 `draft`、当前 `resolutions`、`plan_key: plan.key` 与 `confirm: true`。尚未启动时可用 `POST /model-sheet/edit` 带版本与摘要解锁。 |
| 运行 | 确认后连接 `/ws/{task_id}`。未确认会拒绝启动。终态通过 `GET /delivery` 读取已确认方案、答案、依据和 `result_review`。 |
| 复核 | `POST /result-review` 提交 `key: result_review.key`、`action: "accept"` 或 `"return"`、`feedback` 和 `confirm: true`。退回须写意见，通过 `next_task_id` 打开新版本。 |
| 导出 | 采纳后用 `GET /review.md` 下载本版复核记录。计算报告和 ZIP 可在结果已核验时单独下载。 |

对 `review.items` 中每条 `status="pending"` 的原文，按下列格式为 `resolutions` 数组填写一项。`key` 使用最新的 `review.key`，`id` 取自原文项。关联时 `target` 必须逐字取自该项的 `allowed`。以下是两种不同处理方式的示例。

```json
[
  {"key":"替换为本次核对摘要","id":5,"action":"link","target":"变量 · x、y"},
  {"key":"替换为本次核对摘要","id":6,"action":"exclude","reason":"只计算补货充足时的对照方案"}
]
```

这里的第二项会排除库存要求，不能用来回答原库存题。实际库存题应将它改为 `"action":"link","target":"约束 3 · x + y <= 4"` 并去掉 `reason`。无需处理的任务可不传 `resolutions`。服务端会从原件和当前草稿重建核对清单，拒绝漏项、重复、错误关联或过期决定。工作区的 `inputs/confirmed/decision.json` 保存原文对照和逐条决定，新记录使用第 3 版。历史第 1、2 版记录仍按原规则复算。

拟方案用 `POST /model-sheet/plan/preview`，传版本、摘要与 `feedback`。解读用 `POST /result-review/explain/preview`，传当前复核 `key` 和 `feedback`。只有 `available` 为真且用户明确同意本次内容和费用后，才向去掉 `/preview` 的对应路径提交原请求、`request_key` 和 `confirm: true`。响应后重新读取方案或交付版本。请勿自动重试。

## 查看结果与导出

在 **验证与审核详情** 中查看运行和证据。**下载 MD 报告** 获取计算报告，对应 `GET /api/tasks/{task_id}/guidance.md`。**下载复核记录 MD** 则另存已采纳的范围、原文差异、排除理由、方法和计算事实，单独标明未核验的假设与 AI 解读。报告和复核记录都可供你撰写论文时参考。

**下载工作区 ZIP** 对应 `GET /api/tasks/{task_id}/workspace.zip`。无图任务也可下载。包内的 `workspace_manifest.json` 列出任务状态、运行时版本、报告摘要及各文件的路径、大小和 SHA-256。请将页面显示的本次 ZIP 摘要另存到包外，接口也会通过 `X-Workspace-SHA256` 返回它。同一任务、文件与运行环境未改变时，重复下载的 ZIP 摘要应一致。另建任务会产生新的摘要。包内含原始题面和数据，分享前请先检查。

### 离线核验下载包

在另一目录准备同版本项目和 Python 依赖。从仓库根目录进入后端，将下例中的路径和摘要替换为这次下载的实际值。

```powershell
Push-Location backend
$env:LITELLM_LOCAL_MODEL_COST_MAP = 'True'
..\.venv\Scripts\python.exe -B -X utf8 -m scripts.verify_workspace "D:\复核\任务-workspace.zip" --sha256 "另存的64位十六进制摘要"
Pop-Location
```

公开题可以再对照冻结原件和独立参考。下例在 `backend` 目录执行。将 `pails` 换成所核对的题号，可选 `norris`、`cutting`、`cp_sat` 或 `cars`。后两题须上传原始的 `question.txt` 及规定附件，保持文件名、内容和换行，不添加其他材料。改过模型的版本即使通过通用复核，也可能不再符合公开题要求。

```powershell
..\.venv\Scripts\python.exe -B -X utf8 -m scripts.check_public_case pails "D:\复核\任务-workspace.zip" --sha256 "另存的64位十六进制摘要"
```

核验器不运行包内程序或 Notebook。它检查原件与清单、模型、执行记录和报告，从工作簿或 CSV 复算有向最短路或带截距直线，也能枚举有限的纯整数模型。请同时查阅 `passed`、`external_digest_checked` 和 `calculations`。确认任务的 `confirmed_model` 还会说明建议来源和是否编辑过。省略 `--sha256` 时无法确认与原下载字节一致。包外摘要应来自可信的下载记录。

当前整包复算要求任务为 `completed`。整数枚举最多 10 万个候选点，并受运算量限制。回归支持 2 至 1,000 对完整观测，原始表最多 1,024 列。动态生成的整数系数、超范围问题、部分交付和阻断诊断不计作整包核验通过。核验器与应用共用部分验证代码，能核对明确表达的算式和表格要求，无法保证任意自然语言的建模解释正确。

### 断线、失败或账单不完整时

- 刷新或断线后，从 **项目** 打开原编号，按状态点 **继续核对**、**复核结果** 或 **打开项目**。服务重启前未结束的任务可能转为失败，先检查已用额度。
- 请求已经发出却缺少用量回执时，会保留预留，暂停该任务的重建和删除。点 **打开项目核对账单**，按模型、时间和请求序号向服务商核实，填写该次总 tokens，点 **确认补记**。只能补记一次，原任务保留失败或取消状态。未查明时不要猜数或重试。
- 若提示证据已变化或返回 HTTP 409，请按 `missing_required_groups` 查缺项，从可信备份恢复原件后重新读取，或用原题另建任务。请勿直接改写已发布工作区。

| 任务状态 | 怎样读报告 |
| --- | --- |
| `completed` | 数学结果通过发布复核。新流程另记 `pending` 待人工复核、`accepted` 已采纳或 `returned` 已退回。 |
| `partial` | 逐题查看已验证的答案，以及其他子题的缺失条件。 |
| `blocked` | 查看阻断位置、缺失输入和恢复动作。任务即使生成了诊断报告，仍可能有零项可发布结果。 |
| `failed` / `cancelled` | 运行失败或已取消。保留任务与已发生的用量，请先核账。 |

同一次运行的工作区保存在 `work_dir/<任务 ID>/`（使用上述配置时）。可按以下顺序复查一个数值。

| 要核对什么 | 工作区文件 |
| --- | --- |
| 题面和数据原件 | `inputs/`、`data/`。确认建模的原始题面目录保存在 `inputs/confirmed/original_catalog.json` |
| 人工确认了什么 | `inputs/confirmed/decision.json` 保存原文对照、人工决定、建议和确认稿，`conditions.txt` 是计算采用的条件。此时 `input_catalog.json` 对应确认条件 |
| 哪些条件和数据进入了建模 | `input_catalog.json`、`evidence_profile.json`、`problem_spec.json` |
| 模型用了哪些变量、假设、目标和约束，审核通过了哪些子题 | `model_ir.json`、`model_review.json`、`approved_model_ir.json` |
| 哪些计算真正执行，数值对应哪个结果 | `execution_manifest.json`、`result_registry.json`，以及运行时生成的 `notebook.ipynb` |
| 为什么可以发布，下载文本是否与复核版本一致 | `verification_report.json`、`guidance_audit_report.json`、`guidance.md`。审计回执含 `publication_status` 和报告 SHA-256 |

如果求解器给出了候选值，先看 `result_registry.json` 的 `verified_results` 是否登记该答案，再核对报告中的数值。阻断任务也会出具审计回执，`publication_status` 表明该报告公布的是已验证答案还是阻断原因。

要复查“两种方法比较过吗”，可在 `verification_report.json` 中查看 `model_adequate.numerical_validation.baseline_comparisons`。每条实际比较记录给出指标、基线值、模型值及其结果引用。只有候选名称、缺少针对该候选的比较证据时，记录为 `not_assessed`。

## 公开数据与复算

### 实验版的证据

**单次授权的路网示例。** 官方 DeepSeek Flash 第一次选对时间列，但把路径误称为连续问题。第二次根据反馈改为按距离选路并纠正表述。模拟审核明确排除了原时间目标，工具核算出 3 公里。第三次解读被格式检查拒绝，具体字段无留档。修订格式说明后，第四次解读通过检查，计算包保持不变。共 8,250 tokens，模型请求合计 22.891 秒，保守估算 0.066 元。额度已关闭。该实验由程序模拟方案确认，留待用户复核结果，不计入盲测。

[原表](backend/tests/fixtures/reviewed_route/roads.csv) · [脱敏回执](backend/tests/fixtures/reviewed_route/receipt.json) · [实测计算包](backend/tests/fixtures/reviewed_route/trial.zip) · [穷举和篡改测试](backend/tests/test_reviewed_route_trial.py)

在安装依赖后从仓库根目录执行以下命令，可用预先保存的摘要核对下载包，并在本机重新计算公开样例和固定对照。

```powershell
$env:LITELLM_LOCAL_MODEL_COST_MAP = 'True'
Push-Location backend
..\.venv\Scripts\python.exe -B -X utf8 -m scripts.verify_workspace tests/fixtures/reviewed_route/trial.zip --sha256 7f4a35562ddad2446504b9c2bc6d3627588f5c890fc06ed53932cccd1976f177
..\.venv\Scripts\python.exe -B -X utf8 -m pytest -q tests/test_reviewed_route_trial.py tests/test_guided_benchmarks.py -k "v3 or route_trial"
Pop-Location
```

| 新流程离线对照 | 本次结果 | 复核方法 |
|---|---|---|
| [OR-Library 多维背包 7 例](backend/tests/fixtures/guided_benchmarks/sources.json) | 3 例与已知最优值一致，4 例在确认前超限 | 逐个枚举原始二进制向量。超限任务不运行、不出结果包 |
| R 的 faithful、rock、cars 数据和 OR-Tools 三变量题 | 4 例均符合参考结果 | 对原表另算系数与残差或枚举全部可行整数点 |
| [固定对照](backend/tests/fixtures/guided_benchmarks/controls.json) | 36 道整数题、24 道回归题均与参考值一致 | 上传、审核、运行、下载复算后模拟采纳，并检查复核记录 |
| 100 组小型有向图 | 每组最短距离与选中边都符合穷举 | 按原始十进制边权和行号枚举简单路径，仅检验算子与复算 |

公开材料共 11 例，其中 7 例完成复算。另 4 例超出可处理范围，不能按成功解题统计。离线对照均不使用在线模型。程序模拟的采纳不计作独立用户试用。

### 原文核对与容器实测

在[应用版本 bcc8392](https://github.com/qinghuan-yu/MCMer/commit/bcc8392e0ddc3a68fc14fa09eeb727448811f573)上，通过前端代理提交 HTTP 请求和 WebSocket 任务，分别下载报告和 ZIP。实测使用此后加入的本机端口配置。以下六项是有针对性的功能验证，不是独立用户试用或陌生题正确率统计。未调用在线模型。

| 输入 | 处理过程 | 核对结果 |
|---|---|---|
| [原始整数题](backend/tests/fixtures/guided_benchmarks/reviewed/baseline.zip) | 本地草稿直接确认 | 12 个可行点，唯一最优值 23 |
| [写明总和上限](backend/tests/fixtures/guided_benchmarks/reviewed/total.zip) | 识别 `x + y <= 4` 后直接确认 | 11 个可行点，唯一最优值 22 |
| [隐含库存限制](backend/tests/fixtures/guided_benchmarks/reviewed/stock-retest.zip) | 初稿、遗漏判断和过期判断均被拦截，手填约束并关联两条原文 | 同样得到 22，结果包中保留两条人工判断 |
| [车辆数据](backend/tests/fixtures/guided_benchmarks/reviewed/cars.zip) | 贴题面并上传 50 行 cars.csv，直接确认 | 斜率 `26937/6850`，截距 `-301042/17125` |
| 车辆题另加“只保留前十条记录” | 直接确认返回 400 | 待核对，未发布结果 |
| 1997 年国赛 B《截断切割》 | 直接确认返回 400，提示多问与次序优化的限制 | 待核对，未发布结果 |

四个 ZIP 共 101 份材料，另在 Windows Python 3.11 和 3.12 环境按包外摘要复算。重验时先从[六项回执](backend/tests/fixtures/guided_benchmarks/reviewed/receipts.json)取得 `archive_sha256`。也可以在 `backend` 目录运行以下命令，检查上述包及两次拒绝记录。

```powershell
$env:LITELLM_LOCAL_MODEL_COST_MAP = 'True'
..\.venv\Scripts\python.exe -B -X utf8 -m pytest -q -p no:cacheprovider tests/test_sheet_conditions.py -k portable
```

### 早期公开数据对照

在[固定版本 e092a77](https://github.com/qinghuan-yu/MCMer/commit/e092a773861166e7d7adc43e964b6bbf5ca8b6ac)上，9 个公开数据任务中有 **5 个完整交付，4 个超限未交付**。脚本通过工作台接口上传[题面和数据](backend/tests/fixtures/guided_benchmarks/inputs)，直接确认本地草稿，检查页面取数接口、Markdown 和下载包。未把参考答案送入任务，也没有调用在线模型。以下成绩只代表明确写出数学条件或列角色的样例。

| 数据 | 工作台结果 | 核对依据 |
|---|---|---|
| [OR-Library mknap1](https://people.brunel.ac.uk/~mastjjb/jeb/orlib/mknapinfo.html) 第 1 至 3 题 | 目标依次为 3800、8706.1、4015，均为唯一最优 | 与[原题库公布值](https://people.brunel.ac.uk/~mastjjb/jeb/orlib/files/mknap1.txt)一致。另按原始矩阵独立枚举，分别有 28、644、22,158 个可行解 |
| 同一题库第 4 至 7 题 | 确认阶段拒绝，未发布答案 | 前两题超过候选点上限，后两题超过编辑容量。保留全部 7 题的记录 |
| [R faithful](https://stat.ethz.ch/R-manual/R-devel/library/datasets/html/faithful.html) 的 272 对观测 | `waiting ≈ 33.47439702 + 10.72964140 × eruptions` | 用原始观测的成对差分按分数复算截距、斜率和残差平方和 |
| [R rock](https://stat.ethz.ch/R-manual/R-devel/library/datasets/html/rock.html) 的 48 对观测 | `peri ≈ −471.43579290 + 0.43875439 × area` | 同法复算。两组拟合只描述所选列，不评价预测能力 |

[数据来源和完整分数](backend/tests/fixtures/guided_benchmarks/sources.json) · [逐题回执和 ZIP 摘要](backend/tests/fixtures/guided_benchmarks/receipts.json) · [原始下载包](backend/tests/fixtures/guided_benchmarks/workspaces) · [核验测试](backend/tests/test_guided_benchmarks.py)

另将第一批[三道旧题](backend/tests/fixtures/guided_benchmarks/previous/attempts.json)用原件走一次确认建模，与上表分开记录。[NIST Norris](backend/tests/fixtures/guided_benchmarks/previous/norris.zip) 直接确认后，两个系数均与认证值相符。[Milk Pails](backend/tests/fixtures/guided_benchmarks/previous/pails.zip) 的初稿为空，测试时补写非负整数目标 `最大化 26s + 783m` 及约束 `26s + 783m <= 882` 后，得到 `s = 3、m = 1` 和 861。当前版本还要逐段核对原文，再次手填复算仍为 861。《截断切割》仍没有可确认的模型或报告。前两个包可用下文的 `scripts.check_public_case` 分别按 `norris`、`pails` 核对。这次未调用在线模型，原实测 0/3 的记录保留。

在装好依赖的仓库根目录执行以下命令。79 项检查包含来源与摘要 1 项、上述 9 个任务、[60 组固定合成对照](backend/tests/fixtures/guided_benchmarks/controls.json)以及 9 份下载包复算。复算包中有 5 份来自本轮、4 份来自此前浏览器试算。合成对照含 36 个整数规划和 24 组回归，全部通过。各项存在重复，不用于估计陌生题目的正确率。

```powershell
$env:LITELLM_LOCAL_MODEL_COST_MAP = 'True'
$env:OPENBLAS_NUM_THREADS = '1'
$env:OMP_NUM_THREADS = '1'
Push-Location backend
..\.venv\Scripts\python.exe -B -X utf8 -m pytest -q -p no:cacheprovider tests/test_guided_benchmarks.py
Pop-Location
```

## 离线复现

从完成上述本地依赖安装的仓库根目录运行以下命令。测试同时覆盖本地确认建模和旧版自动流程。需要模型回复的测试使用模拟服务或公开回放，实际运行求解、验证与报告导出，无需配置 API Key。

```powershell
$env:LITELLM_LOCAL_MODEL_COST_MAP = 'True'
$env:OPENBLAS_NUM_THREADS = '1'
$env:OMP_NUM_THREADS = '1'
Push-Location backend
..\.venv\Scripts\python.exe -B -X utf8 -m pytest -q -p no:cacheprovider tests
Pop-Location
node --experimental-strip-types --test frontend/tests/verificationLayers.test.ts frontend/tests/workbenchComponents.test.ts
pnpm --dir frontend build
```

SciPy 例题用穷举核对最优解，`(1, 2)` 和 `(2, 2)` 都使目标 y 达到 2。成对测试先去掉资源上限，验证求解前会报告缺少哪项输入，再补上上限或更正证据引用，检查工作台能否发布正确答案。四资产例题把求解结果与独立枚举的 81 种收费情形进行比较。[整数规划测试](backend/tests/test_scipy_milp_guidance.py) · [修订与阻断测试](backend/tests/test_workbench_guidance_controls.py) · [四资产测试](backend/tests/test_portfolio_harness_loop.py)

## 历史验收记录

在 Google OR-Tools 公开整数规划题上，DeepSeek Flash 通过修复后的工作台完成了从题面到报告的真实运行。求解结果为 **x = 3、y = 2、目标值 23**，独立枚举确认这是唯一最优解。任务状态为 `completed`，发布状态为 `verified`，五条答案记录引用同一个解。该轮共 9 次模型请求、81,320 tokens，用时 87.875 秒。[复测题面](backend/tests/fixtures/ortools_simple_mip/question.txt) · [实际导出的报告](backend/tests/fixtures/ortools_simple_mip/verified_guidance.md) · [复测回执](backend/tests/fixtures/ortools_simple_mip/live_retest_receipt.json)

同一题的首次实测也算出目标值 23，但四项答案引用了执行清单中不存在的证据名，最终为 `blocked`，正式发布 0 项。这次失败促使工作台在模型提交时反馈无效引用。修复后的全套离线回归为 **988 项通过，0 项跳过**，其中 2 项历史响应回放依赖本机留存材料。[首次实测回执](backend/tests/fixtures/ortools_simple_mip/live_receipt.json) · [验收与历史记录](docs/compute_first_guidance_plan.md)

原始示例报告保留了当时的文字，其中将连续松弛称为最优性依据。该次执行记录实际给出了整数求解器的原始界和对偶界，二者都是 23，相对间隙为 0。当前报告根据执行记录展示这些值，并将模型拟议的方法标明来源。独立穷举属于验收时的外部核算。

**Anscombe 第一组公开数据的一元线性回归。** 在版本 `4315ee0`，DeepSeek Flash 为 11 对观测提交了带截距的最小二乘模型，并通过数学审核。编译时，工作台把表和拟合结果误判为矩阵和标量，求解未执行，报告为 `blocked`。这轮耗用 8 次请求、129,718 tokens、167.281 秒。原版本随后离线重放了全部 8 条响应，重现了相同的报告。[题面](backend/tests/fixtures/anscombe_linear_fit/question.txt) · [原始工作簿](backend/tests/fixtures/anscombe_linear_fit/observations.xlsx) · [实测回执](backend/tests/fixtures/anscombe_linear_fit/live_receipt.json)

修复结构化输出后，用同一批模型动作走默认流程，再从原始已审核模型直接复算，两条离线路径都发布了相同的报告。拟合直线为 **y₁ = 3.0000909091 + 0.5000909091 x₁**，11 行拟合值和两个系数均经独立核对。报告中的截距、斜率及两者汇总共享同一份拟合证据。修复后的建模上下文有所变化，8 个历史请求中有 3 个与新请求完全一致。该修复的验收使用离线重算。[实际导出报告](backend/tests/fixtures/anscombe_linear_fit/offline_verified_guidance.md) · [双路径验收回执](backend/tests/fixtures/anscombe_linear_fit/offline_repair_receipt.json)

上述历史版本后端离线回归 **1045 项通过，0 项跳过**，其中两项使用本地历史回放材料，前端构建通过。新版本的[离线验收与盲测规则](docs/compute_first_guidance_plan.md)另行记录。已知示例和算子测试均不能用来估计真实新题的整题成功率。

## 项目与许可证

`main` 为数学建模工作台。原主分支保存为 [main-before-modeling-workbench-20261120](https://github.com/qinghuan-yu/MCMer/tree/main-before-modeling-workbench-20261120)。感谢 MathModelAgent 对本项目早期方向的启发。

MCMer 采用 GPL-3.0-only 许可证。[许可证全文](LICENSE)
