# BioQuorum 代码复核 · 2026-12-12

**修复状态（2026-12-12）**　7 项 P1、9 项 P2 已修复。另行记录的机构在途撤权、两处旧版脱敏缺口和 CI 格式检查也已处理。以下是修复后的复验记录，后半部分保留原始问题和触发步骤。本次复验使用本地源码和合成或公开夹具，未做正式发行验收。

## 修复后复验

| 编号 | 修复结果与复验要点 | 回归入口 |
|---|---|---|
| 1 | 未读文件和读后返回常量均只保留数值比较。样本 8、9 实际均值 8.5，不能支持报告 1.24。样本 1.22、1.26 的均值与报告一致，可升级。核对了旧事件、重放和原始材料撤回。 | [隔离内核](../../tests/integration/test_measured_recalculation.py) · [独立复算](../../tests/unit/tools/test_recalculation.py) · [旧运行](../../tests/unit/storage/test_measured_evidence.py) |
| 2 | 在原页检查被摘录省略的数字、复合单位及上下界。保留完整复合单位、指数和小数的正例。 | [PDF 数量边界](../../tests/unit/tools/test_measured_readers.py) |
| 3 | 可能改变显示值的 Excel 数字身份列拒收并提示改用文本。文本编号保留前导零。 | [报告导入](../../tests/unit/tools/test_measured_import.py) |
| 4 | 合并后只改性质仍保留原候选、构建体及批次，明确转移归属单独验证。 | [归属表单](../../web/src/MeasurementReviewForms.test.tsx) · [拆分回放](../../tests/unit/storage/test_measured_revisions.py) |
| 5 | 只编辑当前可见的权限。重开项目后网络通配撤销和指定目标撤销仍生效，模拟 SSH 提交次数为零。 | [设置](../../tests/unit/application/test_settings.py) · [提交](../../tests/unit/test_compute_jobs.py) |
| 6 | 再次新建会话后草稿为空，实际 POST 使用新会话 ID、零附件、Auto。修订原计划仍保留引用和附件。 | [Chrome 上传流程](../../tests/e2e/workbench.cjs) |
| 7 | 中断续跑时 Python、R 重发同一写入代码会被拦截并指向原回执，改超时或删输出声明也不能重做。简单字面量赋值仍可重建。 | [续跑与文件写入](../../tests/unit/agent/test_loop.py) |
| 8 | 拒绝可识别的参数重绑定。历史歧义、无区分指标且读数不变的结果显示为无法区分，仍计入分母。 | [替换规则](../../tests/unit/core/test_comparison.py) · [判读](../../tests/unit/application/test_comparison_record.py) |
| 9 | 交接记录能解析计划、比较组、被引用的指标和基准。关闭后的结果不会倒填，未引入整个子会话。 | [交接包](../../tests/unit/application/test_hypotheses.py) · [时点](../../tests/unit/application/test_comparison_execution.py) |
| 10 | 撤回条目排在末尾时，研究者可单独记录停止理由，仍不能改写旧预测。 | [停止决定](../../tests/unit/application/test_hypotheses.py) |
| 11 | 计算 CLI 的 plan、run 和 attach 在 SDK 持锁时均被阻止，释放后正常挂接。 | [项目锁](../../tests/unit/test_compute_jobs.py) · [跨进程计算](../../tests/integration/test_compute_cli.py) |
| 12 | 显式重试标识与有损脱敏问题首次组合返回 `invalid_request`，已有标识发生冲突则返回 `conflict`。不存原文或额外敏感指纹。 | [SDK 重试](../../tests/unit/sdk/test_project.py) |
| 13 | 撤销同意后，默认和显式 worker 都不会被调用，SDK 返回 `policy_denied`。 | [SDK 撤权](../../tests/unit/sdk/test_project.py) |
| 14 | 仅手工测量的项目发生关联材料更正、撤回或机构修订时，旧台账提交被拒绝。无关材料和历史信封另测。 | [版本与回放](../../tests/unit/storage/test_measured_revisions.py) |
| 15 | 仅更正归属或性质后可以重核，撤回依赖材料则禁止重核。Chrome 复验了两条测量的按钮和后续等级。 | [工作台实测流程](../../tests/e2e/measured.cjs) |
| 16 | ChatGPT 路由只设置美元预算会在探索前拒绝，费用不可得时按缺失用量停止。 | [预算](../../tests/unit/agent/test_loop.py) |
| 在途响应 | 机构权限在最后一次响应返回前、导入写盘前撤销均拒绝保留。未写入项目文件、内容库或材料事件。 | [授权时点](../../tests/unit/application/test_institutional_sources.py) |
| 脱敏 | 普通回复、预算收尾、手动及自动摘要统一脱敏。用合成标记检查分片、事件、重建历史和导出 ZIP 中的 10 个文件，未找到原标记。 | [回复与摘要](../../tests/unit/agent/test_loop.py) |
| 格式 | 格式化原来的三个文件，复查仓库格式通过。 | [CI 检查](../../.github/workflows/ci.yml#L14) |

### 本机验证结果

- 默认后端 1,138 项通过，39 项按标记排除。离线集成及出站限制测试 22 项通过，10 项依赖 Linux bubblewrap 的用例在 macOS 跳过，另 3 项未选入。真实 Python 与 R 内核验证了 CSV 列统计，双语研究包导出后独立回放通过。
- 前端 46 项测试和 TypeScript 通过。随包工作台与独立构建逐文件相同。22 组 Chrome 场景均通过，包括上传、恢复、比较、机构来源、实测报告与 HER2。
- 10 条导入契约、Ruff check、Ruff format、Pyright、离线锁文件和 Git 空白检查均通过。只复验了本机命令，未触发远端 CI。
- [实测数据评测](../../evals/v1_6_measured_evidence.py)与[已冻结结果](../../evals/assets/v1.6-measured/observed.json)逐字段一致。回答审查离线复测在手写开发集命中 22/25，误报 0/139，在冻结的模型答案留出集命中 29/31，误报 9/163。单列的缺失证据小样本命中 1/1，误报 2/6。没有使用真实付费模型、机构端点、远程 GPU 或真实 CRO 数据。

### 兼容性与使用范围

旧事件和已交付的研究包不改写。没有独立复算记录的旧运行仍可查阅，但不能单凭数字相符升级。可重新核对的是可完整识别的单文件 CSV 列统计，复杂拟合、筛选及多步计算仍保留原报告依据。旧版已导入的 PDF 读数和 Excel 归属也不会自动重提取。涉及这些情形的既有项目应对照原件复核。[支持范围与复验示例](v1.6-acceptance.md#162-实测报告录入与证据等级) · [ADR-069](../adr/069-evidence-and-recovery-boundaries.md)

## 原始审查记录

以下保留修复前的复现条件、判断及建议。代码位置对应 `8cc52db`，当前实现和测试见上表。

## 范围与判断依据

本地没有 v1.0 标签。以首次准备 `1.0.0rc1` 的 `c93b476` 为起点，含该提交，至 `main` 的 `8cc52db`，共 26 个提交、425 个变更文件，含代码、测试、资料与构建产物。审查开始时工作区干净，最新一笔 1.6.2 在本地，比本地跟踪的 `origin/main` 多一个提交。版本号按路线图分段，包版本仍为 `1.0.0rc1`。

重点核对工作台、CLI、SDK 到事件、投影、工具和导出的调用链。下列行号对应 `8cc52db`。复现使用临时项目、合成或公开夹具，未接触真实 CRO、机构或生产项目数据。P1 表示可能悄然改变研究记录、权限或下一次执行，P2 表示特定条件下的判读、交接、并发或操作错误。分级用于安排修复顺序。

## 原始 P1 · 7 项

### 1. 没有读取原始数据也能获得“可重算” · 1.6.2

沿用[隔离 kernel 集成用例](../../tests/integration/test_measured_recalculation.py#L14)，把原始两行改为 8 和 9，报告仍为 1.24 mg/mL。运行声明了该文件，代码只发布常量 1.24。真实隔离 Python kernel 成功结束后，关联重算仍得到 `recomputable`。这两行的均值应为 8.5。

[输入追踪](../../src/bioquorum/core/program_lineage.py#L67)按声明的路径和哈希建立直接依赖，[等级判定](../../src/bioquorum/storage/projections/measured.py#L201)又以这条依赖和数值相符作为充分条件。应区分声明、实际读取和结果对输入的依赖。无法证明时保留“有出处”。补测未读文件、读完仍返回常量、真实重算三种情况，并检查旧记录重新投影后的等级。

### 2. PDF 可以把部分数值或有条件的读数登记为精确值 · 1.6.2

用三页合成 PDF，经材料登记和 `verify_pdf` 导入。下列三项全部被接受，均为 `sourced` 且归属待确认。人工确认只核对归属，不能补上数字校验。

| 页面原文 | 被接受的提议 | 丢失的信息 |
|---|---|---|
| `1 234 nM` | `234 nM` | 分组数字的高位 |
| `2 nM / mg` | `2 nM` | 复合单位的分母 |
| `3 nM or less` | `3 nM` | 上界限定 |

[摘录检查](../../src/bioquorum/tools/measured_pdf.py#L125)只检查紧邻字符和有限的限定词，[导入判断](../../src/bioquorum/tools/measured_import.py#L249)据此收行。应在原页上识别完整数量、单位和限定语，遇到歧义保留拒收原因。测试应覆盖摘录故意或无意截短的情况。

### 3. Excel 显示的克隆号 007 会被确认给另一个候选 7 · 1.6.2

在项目内分别登记 `007` 和 `7`。用 XLSX 自定义数字格式 `000` 显示底层数值 7。导入后 B2 的测量被记给 `7`，归属状态直接为 `confirmed`。

[样式筛选](../../src/bioquorum/tools/measured_tables.py#L53)接受这种格式，[身份匹配](../../src/bioquorum/tools/measured_import.py#L196)只看到底层字符串。身份列需要保留单元格类型和格式。无法可靠还原时拒收该行并提示改用文本。用有前导零的文本、带格式的数字和同项目的同形别名做回归。

### 4. 合并期间只改性质名称，拆分后测量仍留在另一候选 · 1.6.2

给 A 导入一条未绑定构建体和批次的测量，将 A 合并至 B。只修改性质名，未指定新候选。拆分后该测量仍归 B，A 失去这条记录。

[批量更正](../../src/bioquorum/storage/projections/measured.py#L149)将当前合并目标写回原始身份。[工作台表单](../../web/src/MeasurementReviewForms.tsx#L19)也用合并后的 ID 初始化并[连同未改字段一起提交](../../web/src/MeasuredSourceForms.tsx#L122)。只更正性质时应保持原候选、构建体和批次。分别覆盖仅改性质和明确转移归属两种操作，拆分后再重建投影核对。

### 5. 修改一项可见权限会清除其他撤销记录 · 1.0 后的设置与计算入口

公开项目已有网络通配撤销和单个连接器撤销。工作台只取消 Python 执行权限，保存并重新打开，原网络和连接器限制消失。使用离线 SSH 工作端替身，同一计算任务从被拒绝变成提交一次。另测 `network/packages:python`，Auto 的权限判断从不能自动放行变为无需询问。

[工作台](../../web/src/Settings.tsx#L93)只提交可见项，[后端合并](../../src/bioquorum/application/settings.py#L295)只保留两种前缀的隐藏项。应只替换本次可编辑范围，保留范围外的全部撤销。回归要在重开后检查实际工具是否执行。未发生真实外联。

### 6. 再次新建会话会沿用上一份草稿、附件和 Full 权限 · 1.0 后的工作台

Chrome 中点 **New session**，填写草稿、选择 Full、上传一个 CSV，暂不提交。再次点 **New session**。原草稿和附件仍可见。改写问题后，实际发送的下一次轮次请求仍有一个附件，权限仍为 `full`。复现使用固定回复，未向远端模型发送文件。

[会话组件](../../web/src/App.tsx#L129)用会话 ID 作为 React key，首页两次都是空串。[新建动作](../../web/src/App.tsx#L279)没有清除[上传时预建的会话](../../web/src/App.tsx#L246)和表单状态。每次明确新建时应隔离草稿、附件、会话引用和权限。保留旧草稿时应提供明确的返回路径。回归要断言实际提交的会话 ID、附件及权限。

### 7. 中断后续跑可重复追加同一份文件 · 1.0 后的 Agent 与 1.5 SDK

通过 SDK 启动研究，第一次单元格已向文件追加一行并有成功回执。等待下一次模型响应时取消，再续跑。固定模型再次提出相同参数的调用，模拟内核让临时文件从一行变成两行，日志中有两次成功运行。触发条件是模型重提同一操作。

[可重复性判断](../../src/bioquorum/agent/loop.py#L62)无条件放行 Python 和 R，连声明了 `output_files` 的写入也会跳过[重复检查](../../src/bioquorum/agent/loop.py#L253)。按 [ADR-043](../adr/043-turn-recovery.md) 的恢复要求，已完成的写入应复用原回执，未知副作用需核实。保留纯内存恢复用例，增加追加写、覆盖写和写后中断的反例。此次执行了 Python 路径，R 共用同一判断。

## 原始 P2 · 9 项

### 8. 改动的参数被覆盖，比较仍可判为稳定 · 1.1

在 Python 单元格里先写 `cut = 1`，再写 `from math import pi as cut`，最后统计 `range(5)` 中大于 `cut` 的数。把初值改成 2 通过了[替换检查](../../src/bioquorum/core/comparison.py#L94)。实际执行时两次用的都是 π，结果均为 1。未指定区分指标且决策相同时，[判读逻辑](../../src/bioquorum/application/comparisons.py#L289)会给出 `stable`。

Python 的检查只数 `ast.Name(Store)`，遗漏了导入别名。R 的 `cut <- 1` 后接 `cut <- median(xs)` 也通过了解析。应拒绝可识别的重新绑定，无法确认干预生效时给出 `uninformative`。本例分别验证了 Python 替换、执行和判读，R 只验了解析，未运行完整比较任务。

### 9. 研究线交接包中的方法比较无法追溯到原记录 · 1.3

仅把父会话加入研究线，运行方法比较，在假设中引用基线组并导出。交接摘要里有指标值和计划、运行 ID，但 `records.json` 找不到计划和比较组完成事件，嵌套的会话包也只有父会话。按比较组的事件 ID 调用 `program_record.record` 得到 `LookupError`。

[比较摘要](../../src/bioquorum/application/comparisons.py#L230)引用了[子会话](../../src/bioquorum/application/comparison_execution.py#L144)的结果，[导出字段清单](../../src/bioquorum/application/program_record.py#L256)和[记录收集](../../src/bioquorum/application/program_record.py#L323)没有收齐对应证据。回归时应逐一从离线包解析引用，只收入冻结时点之前的必要记录，同时验证子会话后续内容不会被带入。

### 10. 撤回一项假设后，工作台可能无法记录停止理由 · 1.3

第一版 A 排第一、B 排第二。第二版引入新证据，撤回 A，B 排第一。[保存顺序](../../src/bioquorum/application/hypotheses.py#L121)是 A、B，A 的名次为空。[工作台](../../web/src/Hypotheses.tsx#L78)将空名次排到末尾。第三次仅填写停止理由，按界面顺序提交 B、A 会被[存储校验](../../src/bioquorum/storage/hypotheses.py#L149)拒绝，要求再揭示一条证据。按原顺序提交成功。

已用与界面相同的排序重放请求。可保留原顺序提交，并让校验分别检查有效排名、并列关系和已撤回条目的内容。测试应覆盖只记录停止及真正篡改既有预测两种情形。

### 11. 计算 CLI 能在另一个进程持有项目锁时写入 · 1.4

SDK 用 `async with open_project(...)` 持锁，另一进程对模拟的已完成任务执行 `bq compute attach`。命令退出码为 0，同一会话的事件数由 1 变到 4。持锁方准备导出或更新的项目可能同时发生变化。

[attach](../../src/bioquorum/cli/compute.py#L73)、[plan](../../src/bioquorum/cli/compute.py#L31) 和 [run](../../src/bioquorum/cli/compute.py#L60) 直接使用 `workspace.load`。应复用[项目入口的加锁逻辑](../../src/bioquorum/cli/project.py#L23)。本次跨进程复现了 attach，另两项为代码检查。补测占用期间返回项目忙、零事件追加、零远端提交，释放后正常运行。

### 12. SDK 将两个不同的问题当成同一请求的重试 · 1.5

同会话内复用一个 `request_id`，先提交 `Summarize https://example.org/report#compound-A`，再将片段改成 `#compound-B`。收到相同轮次 ID，未按 [ADR-061](../adr/061-python-sdk.md) 返回冲突。[提交](../../src/bioquorum/application/controls.py#L378)和[重试比较](../../src/bioquorum/application/controls.py#L308)都会先脱敏，两个不同片段被抹去。

应在无法可靠区分原请求时明确拒绝有歧义的重试，或用保护敏感信息的方式比对。保留相同参数重试用例，补测不同片段和不同附件。不要为解决冲突检查而把原始敏感内容或易猜值的裸哈希写入历史。

### 13. 显式选择的模型失去授权后，SDK 续跑返回错误类别 · 1.5 / 1.6.0

在机密项目中明确指定 worker，轮次中断后撤销披露同意，再用 SDK 续跑并等待结果。路由正确拦截了调用，未向模型提交请求。SDK 却得到 `research_failed`，调用方无法据此提示研究者重新授权。

[路由层](../../src/bioquorum/models/routing.py#L70)记录的拒绝消息与抛出的异常文本不同，[轮次读取](../../src/bioquorum/application/record.py#L274)依赖字符串完全相同才返回 `policy_denied`。应传递结构化原因，覆盖默认和显式 worker，并同时断言错误码和零外发。

### 14. 只有手工测量时，撤回材料未使旧台账版本失效 · 1.6.1 / 1.6.2

手工登记一条依赖材料的测量。另一窗口撤回该材料后，`needs_review` 变为真，台账版本却没变。使用撤回前的版本把候选改为 `advanced` 仍成功。做过表格导入的对照项目则会报告版本冲突。

[版本失效逻辑](../../src/bioquorum/storage/projections/materials.py#L19)为兼容旧事件，在第一次导入前直接返回。应使旧视图提交能检测到依赖变化，并确保刷新后研究者仍能作决定。回归要同时覆盖纯手工项目、已有导入的项目和旧日志重放。

### 15. 更正性质后需要复核，工作台却隐藏了复核入口 · 1.6.2

Chrome 中先核对 BLI 2.9 nM 和 SPR 3.2 nM 两条记录，再把两条性质都从 KD 改成 KD human。刷新后两条均降到“有出处”并标为待复核。独立一致性核对按钮由两个变为零，关联重算的入口也消失。在独立临时项目中，直接调用应用层的 `check_agreement` 能重新建立有效核对。

[证据读取](../../src/bioquorum/storage/measured.py#L106)正确识别了旧核对依据失效，但[工作台](../../web/src/CandidateLedger.tsx#L76)对所有待复核记录隐藏操作。应按失效原因决定能否重核。原材料仍有效且只改了归属或性质时应允许重核，材料失效的情况继续拦截。

### 16. ChatGPT 路由只设美元预算时，探索可能没有停止条件 · 1.0 后的模型入口

用离线固定回复设置每百万输入和输出 token 各 10 美元，每轮各 1,000 token，预算 0.001 美元。ChatGPT 路由做了 14 次调用，直到第 14 次固定回复主动结束，未出现 `exploration_stopped`。同样设置下，计价的 API 路由完成一次探索后只再做了一次无工具总结。两组均未产生实际费用。

[预算校验](../../src/bioquorum/agent/loop.py#L101)接受非零单价并取消默认步数限制，[ChatGPT 客户端](../../src/bioquorum/models/client.py#L376)始终记录费用未知，[计量器](../../src/bioquorum/agent/budget.py#L39)将未知费用计为 0，且只要有 token 就不认为用量缺失。应在无法计价时要求步数、时间或 token 上限，或按费用不可用停止，不能让未知费用等同于免费。

## 单独记录的事项

### 机构读取在途中撤销授权，已返回的材料仍会保存 · 1.2

模拟机构读取，在最后一个快照返回前通过另一个窗口撤销对应连接器。事件顺序为第 4 条获准读取、第 6 条撤销、第 9 条导入生效。后续新读取会被拒绝。请求发出时已有授权，本次未观察到撤销后发起新请求。

[读取检查](../../src/bioquorum/application/institutional_sources.py#L189)发生在等待响应之前，[收到快照](../../src/bioquorum/application/source_materials.py#L42)后直接[留存材料](../../src/bioquorum/application/source_materials.py#L82)。[ADR-058](../adr/058-institutional-sources.md) 没有明确在途响应的留存规则。建议在留存前再查一次当前权限，用延迟响应覆盖此情形。在规则明确前单列，不计入 16 项。

### 旧版遗留，建议与 P1 一起处理 · 两处模型输出未脱敏就写入事件

在内存项目中用固定模型返回合成凭据标记，普通回复路径会过滤该标记。触发预算后的[最终回答](../../src/bioquorum/agent/loop.py#L315)和[手动压缩上下文](../../src/bioquorum/agent/compaction.py#L112)时，分别能从 `assistant_message` 和 `context_compacted` 事件中读到原标记。两处都能在 `c93b476^` 的代码中找到。未使用真实凭据，未发现真实泄露证据。

建议统一使用普通回复的脱敏路径，并检查事件、重建历史和导出包中均不含合成标记。这是范围开始前已有的缺陷，单独追踪。

### 本地复现 CI 的格式检查失败

[CI 第 14 行](../../.github/workflows/ci.yml#L14)单独运行 `uv run ruff format --check .`。本机使用与锁文件一致的 Ruff 0.17.5，退出码 1。需要格式化的是 [CLI 主入口](../../src/bioquorum/cli/main.py#L180)、[台账测试](../../tests/unit/storage/test_candidate_ledger.py#L462) 和[迁移测试](../../tests/unit/storage/test_migrations.py#L20)。审查阶段未自动格式化，也未查询远端流水线状态。

## 修复前验证范围

| 检查 | 本机结果 |
|---|---|
| 默认 Python 测试 | 1,021 项通过，另 38 项未选入 |
| 离线集成测试与出站限制用例 | 21 项通过，10 项依赖 Linux bubblewrap 的用例跳过，3 项未选入 |
| 分层与静态检查 | 10 条导入契约通过，Ruff check 和 Pyright 通过，Ruff format 失败见上 |
| 前端 | Vitest 13 个文件共 43 项通过，TypeScript 无报错，临时构建与仓库内置工作台逐文件一致 |
| 工作台端到端 | 22 组 Chrome 场景通过，含上传、跨标签撤权、实测报告和 HER2。另做第 6 和第 15 项的界面反例，均复现 |
| 依赖和差异 | 离线锁文件检查及审查范围内的 Git 空白检查通过 |

另用 `BQ_EVAL_OFFLINE=1` 对[审查评测](../../evals/review_eval.py)运行开发集和 `--heldout`。手写开发集命中 22/25，误报 0/139。冻结的模型答案集（`ollama:qwen3:4b-instruct`）命中 29/31，误报 9/163。这项评测针对回答审查，不能据此推断报告导入或台账分级的准确率。

使用已有依赖和本机 Chrome。部分隔离 kernel 场景提示 IOPub 子进程输出不可用，相关断言均通过。未跑真实付费模型、真实机构端点、远程 GPU、Docker 或 wheel 安装验收。以上为审查阶段结果。修复阶段加入的回归测试和复验结果见本页开头。
