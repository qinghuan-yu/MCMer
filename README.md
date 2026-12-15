# MCMer 数学建模工作台

MCMer 默认先在本机整理题面，等你核对模型后再计算。可以直接输入自己的题目、改约束、选择回归列、保存草稿和比较前后两版，**无需 API Key**。工作台用同一套模型审核、求解、证据验证和报告导出流程处理这些任务。

**第一次使用**　启动后点 **试算整数规划 → 确认并计算**。首次结果是 23。再点 **调整条件重算**，把第二条约束改成 `x <= 2`，重新确认后应得到 22。可点 **查看上一版** 回到原结果。

**核验范围**　你负责判断题意和条件是否一致。程序检查的是已确认模型、实际使用的数据与发布的答案。即使计算通过，也请核实是否漏掉了原题的要求。当前支持小型非负整数线性规划和带截距的一元线性回归。可选 AI 建议、旧版自动建模和文档润色使用在线服务。可查阅[公开数据与复算](#公开数据与复算)和[未验收范围](docs/compute_first_guidance_plan.md)。

## 启动工作台

下面两种开发环境都从仓库根目录启动。**仅限可信的本机环境**，工作台没有用户登录隔离，会在本地保存原件、历史任务和网页配置的密钥。启动脚本和 Compose 默认只向本机开放端口。不要将这些端口、工作目录或配置文件公开。

### Docker Compose

已在 Windows 主机的 Docker Desktop Linux 引擎中构建并运行前端、后端和 Redis。先启动 Docker 引擎，然后在 PowerShell 运行。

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

## 在本机计算自己的题目

1. 在 **新建** 中粘贴文字，或点 **添加附件** 放入 TXT、Markdown、DOCX 或有可提取文字的 PDF。上传多份题面时要选主原件。另贴的文字会保留为补充要求。CSV 或 XLSX 可以一起上传。
2. 点 **核对模型**。展开 **原文与模型对照** 检查变量、方向、约束或列的角色。遇到 **需要你核对的原文**，请先补齐模型，再逐条选择对应内容。如果本次确实不纳入某项，需填写理由。无法表达的要求请拆成可独立作答的子问题，避免把简化模型的答案当作完整原题答案。
3. 点 **保存草稿** 可以中途离开，从 **项目 → 继续核对** 恢复。修改模型或替换原件后，原先的人工关联和排除依据需要重新核对。未处理完的原文、没有理由的排除或过期版本都无法启动计算。
4. 点 **确认并计算**。结果页先展示答案及适用条件。展开 **本次确认条件** 比较所用条件和初始建议。在 **验证与审核详情** 或 **计算过程** 中查看证据和日志。
5. 点 **调整条件重算** 可沿用上次确认的模型。要换题面或数据，展开 **修改题面或补充数据**，填写完整新题面或上传表格。同名表格替换旧数据，其他数据沿用。重算会新建关联项目，保留上一版。

### 整数规划

试着粘贴以下文字，或使用[三变量整数规划示例](backend/tests/fixtures/independent_samples/cp_sat/question.txt)。

```text
a、b 均为非负整数。最小化 2a + 3b。
a + b >= 5
2a + b <= 12
b >= 2
```

确认后应得到 `a = 3，b = 2，目标值 = 12`。可展开 **约束余量与最优性** 检查逐条回代和最优解数量。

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

初稿只写出了两条不等式，这时不能直接计算。点 **添加约束**，输入 `x + y <= 4`。将两种产品的说明关联到 **变量 · x、y**，将原料说明关联到 **约束 3 · x + y <= 4**。保存并刷新后仍应保留这两条选择。确认后得到 `x = 2，y = 2，目标值 = 22`。若只按最初的两条不等式计算，最优值会变成 23，所需原料超过库存。

把最后两句换成“x 和 y 的总和不能超过 4。”再试，草稿会直接写出总和限制。两种写法的数学结果相同，第一种需要人判断原料和产量的关系。显示“确认模型已通过核验”只说明所确认的模型通过数学核验，程序不能证明所有原文都已正确理解。

### 一元线性回归

点 **试算一元回归**。核对 `observations.xlsx` 中的 `x1` 和 `y1`，确认后应得到 `ŷ = 3.0000909091 + 0.5000909091 × x`。点 **调整条件重算 → 交换** 可改成以 `y1` 为自变量。两次拟合对应不同的问题。

- 用自己的数据时可一并提交[车辆题面](backend/tests/fixtures/independent_samples/cars/question.txt)和 [cars.csv](backend/tests/fixtures/independent_samples/cars/cars.csv)。先传题面也可以在核对页补表。选择表格和两个不同的原始列，检查前几行预览与总行数。
- CSV 使用 UTF-8。CSV 和 XLSX 均以首行为列名，最多 1,024 列，需有 2 至 1,000 对完整数值观测。所选列名须唯一，自变量要有变化。不要使用缺值或公式单元格。
- 读取所选两列的全部观测，用普通最小二乘拟合带截距直线。工作台另从原表复算系数和残差。结果只描述这组数据，不覆盖按条件筛行、加权、过原点拟合或预测。

### 可选的 AI 辅助填写

在核对页展开 **AI 辅助填写**，先查看发送范围、目标主机与用量预留，再决定是否点击 **确认发送并获取建议**。每个确认建模项目最多一次，仅支持配置为官方 `deepseek/deepseek-flash` 的拆题模型。只发送题面、补充文字及候选表的文件名、表名、列名和行数。表格预览、手填草稿和项目历史不随请求发送。题面和表头也可能含有敏感内容，请先检查。

建议需要人工核对，不会自动启动计算。可以保留自己的草稿或点 **采用建议**。格式无效时可以手填，未知用量需要先核账。本轮只用模拟服务验证了此入口，没有新增真实调用。

### 既有离线示例

在 **其他工具与离线示例 → 入门练习** 里，可选择 **回放整数规划**、**回放一元回归** 或 **补件演练**。这些练习使用固定题面和建模动作，在本机实际运行求解、验证和导出。首页输入框中的材料不会随练习提交。

补件演练会先因缺少 `observations.xlsx` 而阻断。下载示例工作簿，选中后核对工作表、列名和预览，点 **补充数据并重新建模**。新项目应给出上述直线，上一版保留缺件记录。初次安装仍需下载依赖，`LITELLM_LOCAL_MODEL_COST_MAP=True` 可使用随包提供的价格表。

### 用公开材料复算

点 **其他工具与离线示例 → 公开真题**。三份材料都在本地重新计算。2026-12-14 用官方 DeepSeek Flash 首轮实测，**正式交付 0/3**，没有可用于估计已发布答案正确率的样本。27 次请求共 435,734 tokens，均有用量回执。按峰值分档估算约 1.13 元，全按最高单价估算约 3.49 元，账单以服务商为准。

| 公开材料和原回执 | 首轮阻断原因 | 修复后离线核算 |
|---|---|---|
| [USACO Milk Pails 第 4 组](backend/app/guidance/examples/public_cases/pails/live_receipt.json) | 把候选上界误当作无来源结论 | 回放原模型动作。38 个可行点，唯一最优为 (3, 1)，奶量 861 |
| [NIST Norris](backend/app/guidance/examples/public_cases/norris/live_receipt.json) | 未识别报告中的算子参数 | 回放原模型动作。36 行，截距约 −0.2623230738，斜率约 1.0021168180 |
| [1997 国赛 B 截断切割](backend/app/guidance/examples/public_cases/cutting/live_receipt.json) | 草稿假设关联无效，剩余预算不足，未交模 | 脚本补全并模拟审核。枚举 720 种切序，前三组最低费用为 374、437.5、540.5 元，e = 2.5 时三种切序同为 445 元 |

第二批独立授权的真实自动建模正式交付 **1/2**。[OR-Tools 三变量示例](backend/tests/fixtures/independent_samples/cp_sat/live_receipt.json)通过复算，[R cars 数据派生题](backend/tests/fixtures/independent_samples/cars/live_receipt.json)在提交模型前阻断。后来两题走确认建模，均可在不改本地草稿的情况下确认、求解和复算。这些试算不改写前两批实测成绩。两批额度均已关闭，已知样例和修复回放均不计入独立新题盲测。详见[逐题核对及验收判据](docs/compute_first_guidance_plan.md)。

## 配置在线模型

1. 打开顶部的 **设置**，在对应服务商的输入框填入 API Key，点击 **保存 API Key**。
2. 在 **默认模型选择** 中选择与密钥匹配且支持工具调用的模型，点击 **保存模型设置**。首次使用可以让拆题、建模和审核共用这个模型。
3. 若要为拆题和建模指定不同模型，`COORDINATOR_MODEL` 用于拆题，`MODELER_MODEL` 用于建模、来源裁决和数学审核。模型选择顺序依次为运行时的专用模型、运行时的默认模型、环境中的专用模型、环境中的默认模型。网页保存的配置位于 `backend/.local/runtime_config.json`。[环境配置示例](backend/.env.example) · [运行时配置示例](backend/runtime_config.example.json)

项目实测使用的模型标识是 `deepseek/deepseek-flash`。要复用这一配置，可在首次启动前将 `backend/.env.dev` 中的 `COORDINATOR_MODEL` 和 `MODELER_MODEL` 都设为该标识，并填写 `DEEPSEEK_API_KEY`。已有网页模型配置时，按上面的优先顺序选择生效值。启动自动建模后会向所选服务商发送题面、相关数据和工具调用上下文。本地确认计算不使用此在线流程。

在设置页可查看拆题、建模和审核实际使用的模型及配置来源。清除网页中的专用模型和默认模型后保存，才会恢复环境中的配置。请先核对拟发送的数据、服务商和计费方式。

按[示例配置](backend/.env.example)，自动建模或润色任务的各阶段和纠错共享 **12 次请求、250,000 tokens、720 秒和 2 元**。每次请求前按输入、完整输出上限和封装余量保守预留，回执到达后按实际 tokens 重计。官方 Flash 每百万 tokens 至少按 8 元估算。其他模型或第三方地址须先在环境设置 `MODEL_RATE_CNY_PER_MILLION`，覆盖服务商所有档位。缺费率、预留不足或配置变化时停止。估算依赖费率和用量回执，无法替代服务商账单。每个补件重算或润色子任务都有独立上限。

## 使用在线自动建模或润色

1. 展开 **其他工具与离线示例**，选择 **自动建模** 或 **文档润色**。使用在线模型前，请先检查设置和可发送的数据。
2. 自动建模可粘贴文字或点 **添加附件**，然后点 **生成方案**。润色可提交正文与修订要求。
3. 在 **已保存，尚未启动** 页面核对原件、附件、目标主机和费用上限。有缺件时先补传，再点 **启动原任务**。仅打开历史任务不会自动外发。
4. 自动建模中，模型通过 DeepSeek Harness 拆题、定义变量、目标与约束，利用工具反馈纠错。工作台按来源、模型审核、求解和数学核验结果决定是否发布。文档润色只用于编辑文字，不会核验新数据或重新证明结论。

## 确认建模接口

网页默认提交 `modeling_mode: "guided"`。为兼容旧客户端，创建任务时省略该字段会进入 `automatic` 模式，启动后可能使用在线服务。以下是一个本地确认任务的创建请求。

```http
POST /api/tasks
Content-Type: application/json

{"task_type":"guidance","modeling_mode":"guided","question":"a、b 均为非负整数。最小化 2a + 3b。a + b >= 5。2a + b <= 12。b >= 2。"}
```

后续 HTTP 路径相对于 `/api/tasks/{task_id}`。保存、修改和确认均须带上次读取的 `version` 与 `source_digest`。用最新响应更新这两个字段。如果出现 409，请重新读取，核对原件和草稿后再操作。

| 操作 | 接口与字段 |
|---|---|
| 读取 | `GET /model-sheet` 返回原题、表格预览、初始建议、草稿、版本、`review` 和已保存的 `resolutions`。仅完整且未启动的确认任务可用。 |
| 核对 | `POST /model-sheet/review` 提交版本、原件摘要和 `draft`，返回当前模型的原文对照和可关联的内容，不保存、不启动。 |
| 保存 | `PUT /model-sheet` 提交版本、原件摘要、`draft` 和当前 `resolutions`，允许未填完的草稿。 |
| 核对页补表 | `POST /upload` 用 multipart 提交 `file`、`purpose=supplementary_data` 和 `sheet_revision`。最后一项是包含版本与摘要的 JSON 字符串。上传后重新读取。 |
| 确认或解锁 | `POST /model-sheet/confirm` 带版本、摘要、`draft`、当前 `resolutions` 与 `confirm: true`。尚未启动时可用 `POST /model-sheet/edit` 带版本与摘要解锁。 |
| 运行 | 确认后连接 `/ws/{task_id}`。未确认会拒绝启动。终态通过 `GET /delivery` 读取答案和条件。 |
| 调整 | `POST /remodel` 提交 `{}` 新建关联项目，保留旧结果，重新核对后再启动。 |

对 `review.items` 中每条 `status="pending"` 的原文，按下列格式为 `resolutions` 数组填写一项。`key` 使用最新的 `review.key`，`id` 取自原文项。关联时 `target` 必须逐字取自该项的 `allowed`。以下是两种不同处理方式的示例。

```json
[
  {"key":"替换为本次核对摘要","id":5,"action":"link","target":"变量 · x、y"},
  {"key":"替换为本次核对摘要","id":6,"action":"exclude","reason":"只计算补货充足时的对照方案"}
]
```

这里的第二项会排除库存要求，不能用来回答原库存题。实际库存题应将它改为 `"action":"link","target":"约束 3 · x + y <= 4"` 并去掉 `reason`。无需处理的任务可不传 `resolutions`。服务端会从原件和当前草稿重建核对清单，拒绝漏项、重复、错误关联或过期决定。工作区的 `inputs/confirmed/decision.json` 保存原文对照和逐条决定，历史第 1 版记录仍可复算。

可选的 `POST /model-sheet/suggest` 属于收费请求。核对 `ai` 中的发送目标和预留后，需单独提供版本、摘要和 `confirm: true`。上表中的本地流程不依赖它。

## 查看结果与导出

在 **验证与审核详情** 中查看执行正确性、证据可追溯性和模型充分性。点 **下载 MD 报告** 获取报告，对应接口为 `GET /api/tasks/{task_id}/guidance.md`。以后可以从 **项目 → 打开项目** 回看进度和诊断，或选 **查看方案** 阅读报告。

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

核验器不运行包内程序或 Notebook。它检查原件与清单、模型、执行记录和报告，从工作簿或 CSV 重算带截距直线，或枚举有限的纯整数模型。请同时查阅 `passed`、`external_digest_checked` 和 `calculations`。确认任务的 `confirmed_model` 还会说明建议来源和是否编辑过。省略 `--sha256` 时无法确认与原下载字节一致。包外摘要应来自可信的下载记录。

当前整包复算要求任务为 `completed`。整数枚举最多 10 万个候选点，并受运算量限制。回归支持 2 至 1,000 对完整观测，原始表最多 1,024 列。动态生成的整数系数、超范围问题、部分交付和阻断诊断不计作整包核验通过。核验器与应用共用部分验证代码，能核对明确表达的算式和表格要求，无法保证任意自然语言的建模解释正确。

### 断线、失败或账单不完整时

- 刷新或断线后从 **项目 → 打开项目** 回到原编号。尚未启动的任务可继续补传并手动启动。服务重启前未结束的任务可能转为失败，先检查已用额度。
- 请求已经发出却缺少用量回执时，会保留预留，暂停该任务的重建和删除。点 **打开项目核对账单**，按模型、时间和请求序号向服务商核实，填写该次总 tokens，点 **确认补记**。只能补记一次，原任务保留失败或取消状态。未查明时不要猜数或重试。
- 若提示证据已变化或返回 HTTP 409，请按 `missing_required_groups` 查缺项，从可信备份恢复原件后重新读取，或用原题另建任务。请勿直接改写已发布工作区。

| 任务状态 | 怎样读报告 |
| --- | --- |
| `completed` | 所请求结果已通过发布复核。在答案表中查看数值、单位和来源。 |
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
