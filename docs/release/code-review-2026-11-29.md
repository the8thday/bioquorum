# BioQuorum 代码审查 · 2026-11-29

基线为本地 `main` 的 `00537da`。本次修复保留原编号，P1 和 P2 表记载的是修复前行为，行号对应基线。标为“离线”的条目运行了生产函数、API 或事件重放，标为“静态”的条目核对了调用链。

## 修复对照

| 原编号 | 修复后的行为 | 回归验证 |
|---|---|---|
| 1、2 | 区间内的数字必须逐个绑定。NCT 编号与所引文字必须来自同一条试验记录。 | [绑定测试](../../tests/unit/review/test_binding.py) · [完整审查入口](../../tests/unit/review/test_service.py) |
| 3、17 | 失败单元读入的材料会影响同一 kernel 的后续计算。计划审查只采用当前已批准的有效计划。 | [材料依赖](../../tests/unit/provenance/test_program_lineage.py) · [计划审查](../../tests/unit/review/test_service.py) |
| 4、5 | 每次运行保存环境类型与摘要。uv 版本清单可随研究包交付并独立复算。复现认证核对 pixi 锁、kernel 指纹、隔离和结果，旧摘要有歧义时不授予认证。 | [重跑、盲重复及导出](../../tests/unit/verification/test_workflow.py) · [环境与敏感运行记录决策](../adr/055-environment-and-sensitive-records.md) |
| 6 | 代码、输出和命名值在持久化前检查凭据。含敏感内容的计算不能作为成功证据，错误文本经过脱敏。新导出、缓存研究包下载及研究线内的嵌套归档均检查可识别的凭据。 | [运行记录](../../tests/unit/tools/test_python_execute.py) · [历史凭据](../../tests/unit/verification/test_export_credentials.py) |
| 7、11 | uv 自动安装只接受二进制 wheel。pixi 自动安装检查清单、来源及候选二进制锁。首次启用 R 后可在当前 agent 轮次及已连接的 MCP 客户端发现并调用 R 工具。 | [安装和环境选择](../../tests/unit/tools/test_packages.py) · [MCP 客户端](../../tests/unit/mcp/test_server.py) |
| 12、13、14、15 | 版本和 extras 在目标环境核对。新环境包含本次请求的全部包，重试会补齐 kernel 依赖。安装期间互斥，未完成环境不被采用，取消时终止并回收安装进程。 | [安装约束、重试、取消及并发](../../tests/unit/tools/test_packages.py) |
| 8、9 | 历史回答按当时的文件版本打开，重名且无法消歧时不猜测。另一标签页更正材料后，原先打开的结论会显示待复核。 | [历史文件解析](../../web/src/Artifacts.test.tsx) · [双标签页材料更正](../../tests/e2e/scenario_d.cjs) |
| 10、16、22 | CLI 自动批准保留项目显式撤销。分叉会话继承分叉点前的下载。续接和审查在调模型前检查会话是否存在、归属当前项目且处于活动状态。 | [CLI 权限和会话](../../tests/unit/test_run_command.py) · [分叉计算输入](../../tests/unit/tools/test_python_execute.py) |
| 18、19、20 | 刷新后修订计划会保留附件和证据引用。归档会话可查阅，写入端拒绝发起审查等操作。提问和起草计划的请求体上限容得下合法的中文长问题。 | [工作台 API](../../tests/unit/application/test_workbench_api.py) · [Chrome 修订计划和归档流程](../../tests/e2e/workbench.cjs) |
| 21 | 代理以两个方向的最后活动时间判定空闲，客户端发完请求后仍可接收持续到达的响应。 | [代理双向流](../../tests/unit/test_egress.py) |

## 修复后复验

- 默认后端测试 724 项通过，包含 v0.6 到 v0.12 的历史项目回放回归。9 条分层依赖契约、Ruff 检查与格式、Pyright、uv 离线锁文件一致性均通过。
- 使用现有解释器和已安装包，在临时项目通过真实 Jupyter 登记示例命名值 `median = 5 counts`。用正式入口导出 uv 研究包、解压并执行 `sh rerun.sh --run ID`，该值和实际环境指纹均匹配。
- 真实 Chrome 的 16 组端到端流程全部通过，覆盖上传、重载、修订计划后保留附件及证据、归档只读，以及材料更正后原结论页跨标签自动提示复核。前端单测 31 项通过。TypeScript 构建成功，临时重建的产物与分发目录逐文件相同。
- 确定性审查在手写开发集检出 22/25 个预置错误，139 条结论里误报 0 条。在已有模型答案留出集检出 29/31 个预置错误，163 条结论里误报 9 条。另一个缺失证据小样本检出 1/1，6 个负对照里误报 2 个。复测使用冻结的回答缓存，没有调用模型。[评测入口](../../evals/review_eval.py)
- 本机为 macOS。离线集成测试 18 项通过，另有 10 项需要 Linux bubblewrap，在本机跳过。安装器使用替身覆盖包解析、失败、重试等路径，另外用本机临时进程验证了取消后的回收。未联网安装真实依赖或运行付费模型。
- 旧项目事件与已交付副本保持原样。此前已授予的结论状态需要按修复后的规则重新审查，下载到其他机器的旧包无法由本次更改追溯清理。

## P1 · 建议发布前修复

| 编号 | 触发条件与用户影响 | 证据与修复落点 |
|---|---|---|
| 1 | **未记录的统计区间能获得 `reviewed`。** 证据库只有中位数 5，结论另给出四分位区间 `[2, 8]`。两个端点都未绑定，整条结论仍通过。 | 离线，直接提供待审结论给确定性审查，未绑定列表为空。只移除具有明确引用语法的片段，并对区间端点逐个核验。[binding.py 第 293 行](../../src/bioquorum/review/binding.py#L293) |
| 2 | **临床试验引文可以指错研究。** 同一页返回两项试验时，第一项的 NCT 编号可以绑定第二项的标题，结论获得 `grounded`。 | 离线，用公共检索工具的实际输出格式包裹两条模拟记录。来源头使 JSON 解析回退到整页，编号和引文随后分别在整页命中。应先拆记录，再在同一条记录核对完整 ID 和引文。此次未评估语义审查模型。[evidence.py 第 355 行](../../src/bioquorum/review/evidence.py#L355) · [binding.py 第 122 行](../../src/bioquorum/review/binding.py#L122) |
| 3 | **材料更正会漏掉沿用失败单元变量的结论。** 一个单元读入材料后在后续语句报错，下一个单元使用保留的变量成功计算。更正材料时，影响列表遗漏成功单元、命名值及绑定结论。 | 离线，用合法事件重放，下游仅返回失败单元。持久 kernel 可能已改变状态，应保守传递输入依赖，同时仅从成功运行登记有效输出。[program_lineage.py 第 112 行](../../src/bioquorum/provenance/program_lineage.py#L112) |
| 4 | **uv 环境可能被认证为已匹配 pixi 锁。** 使用 `.bq-env/requirements.lock` 后，满足其余重跑条件便可将结论升级为 `reproduced`，超出 ADR-022 的认证条件。 | 离线，用现有隔离内核替身跑完整重跑入口，项目只有 uv 清单，返回 `matched`、`status_eligible=True`、`pixi-lock-and-inventory`。应记录和核对锁的类型、内容与隔离条件。[verify.py 第 272 行](../../src/bioquorum/application/verify.py#L272) · [ADR-022](../adr/022-verification-and-portable-record.md) |
| 5 | **普通 Python 项目装包后无法导出包含该次计算的研究包。** uv 与 pixi 都写入环境摘要，导出器却把每个非空摘要都当作 pixi。 | 离线，一条成功运行、一个有效 uv 清单即可使实际导出入口抛出 `The selected runs do not share an available pixi environment`。导出与独立运行入口需支持相应环境格式，并如实标注可复现范围。[bundle.py 第 304 行](../../src/bioquorum/tools/bundle.py#L304) |
| 6 | **运行记录和研究包可能保留明文凭据。** 如果分析代码、输出或 traceback 含凭据，工具返回处的脱敏无法清除另行写入的 Run 事件或 stdout 对象。成功运行的原始代码和 stdout 对象也可随包交付。 | 静态，核对事件、内容存储和导出路径。应在持久化前统一处理敏感内容；对无法安全保留的代码或输出显式标记重放限制，保证内容与哈希一致。[runs.py 第 82 行](../../src/bioquorum/tools/runs.py#L82) · [runs.py 第 259 行](../../src/bioquorum/tools/runs.py#L259) · [bundle.py 第 246 行](../../src/bioquorum/tools/bundle.py#L246) |
| 7 | **自动装包可在 kernel 沙箱外执行第三方构建代码。** Public 项目的 Auto 模式放行 NETWORK。Python 安装器在宿主启动 uv，允许从源码构建；依赖解析选到源码发行包时，构建后端具有宿主用户的进程权限。项目 venv 只限定安装位置。 | 静态，核对 Auto 授权、子进程创建及本机 uv 的构建选项。应将构建置于受限环境，或仅接受与目标平台匹配的二进制 wheel 并在缺失时明确失败。[controls.py 第 534 行](../../src/bioquorum/application/controls.py#L534) · [packages.py 第 180 行](../../src/bioquorum/tools/builtin/packages.py#L180) · [packages.py 第 320 行](../../src/bioquorum/tools/builtin/packages.py#L320) |
| 8 | **历史回答里的文件链接会指向较新版本。** 两轮都生成 `result.csv` 后，打开第一轮回答里的链接可能得到第二轮的文件。同名异目录也会冲突。 | 静态，所有答案共享倒序扫描整个会话的解析器，basename 可抢先命中。以回答的事件位置和产物 ID 确定版本，优先精确路径，歧义时要求消歧。[App.tsx 第 355 行](../../web/src/App.tsx#L355) |
| 9 | **已打开的结论页可能继续显示撤回材料前的状态。** 另一标签页撤回或替换材料后，待复核事件写入项目流；原标签页只监听会话流，可能持续显示旧结论，手动刷新后才能看到标记。 | 静态，核对材料变更、快照和 SSE 三段。相关项目事件应使受影响会话的快照失效。[materials.py 第 101 行](../../src/bioquorum/tools/materials.py#L101) · [app.py 第 631 行](../../src/bioquorum/server/app.py#L631) · [useRecord.ts 第 42 行](../../web/src/useRecord.ts#L42) |
| 10 | **CLI 会丢掉项目显式撤销的权限。** `bq run --yes` 创建新策略，只复制允许项。项目撤销某一具体目标时，仍保留的同类别通配授权会在新策略里覆盖该目标。 | 静态，核对策略构造、复制与查找顺序。CLI 应复用带撤销集合的原策略，并与工作台共用优先级测试。[runner.py 第 62 行](../../src/bioquorum/cli/runner.py#L62) · [workspace.py 中的默认权限](../../src/bioquorum/application/workspace.py#L556) |

## P2 · 在下列条件下误报、丢失输入或中断工作

| 编号 | 触发条件与用户影响 | 证据与修复落点 |
|---|---|---|
| 11 | 默认项目首次安装 R 包，即使 pixi 安装成功，后续会话仍缺少 `r_execute`。安装器根据语言或 manifest 选择 pixi，kernel 和工具注册读取的是 `kernel.pixi` 配置。 | 离线，在临时目录模拟已就绪的 pixi 文件，默认环境选择返回 `(None, None)`。统一环境选择并刷新可用工具。[packages.py 第 237 行](../../src/bioquorum/tools/builtin/packages.py#L237) · [environment.py 第 23 行](../../src/bioquorum/application/environment.py#L23) |
| 12 | 包已安装时，版本约束和 extras 被查重逻辑丢弃，工具误报请求已满足。 | 离线，通过实际 `invoke` 请求比现有版本更高的版本，得到 `already_installed`。以目标环境满足完整依赖表达式为准。[packages.py 第 254 行](../../src/bioquorum/tools/builtin/packages.py#L254) |
| 13 | 首次创建 venv 成功、安装失败时，残留解释器会被下一轮选为 kernel。更正包名重试会跳过 `ipykernel`，仍可能无法启动。 | 静态，环境发现只检查解释器，安装逻辑只在首次创建时补内核依赖。应验证环境就绪后再启用，重试能修复残留状态。[packages.py 第 318 行](../../src/bioquorum/tools/builtin/packages.py#L318) · [environment.py 第 32 行](../../src/bioquorum/application/environment.py#L32) |
| 14 | 第一次同时请求宿主已有的 A 和缺失的 B 时，A 被标成已装。工具随后在全新隔离 venv 里只装 B 和内核。只要 B 和内核均不依赖 A，切换后的解释器就无法导入 A。 | 静态，发生查重的环境与最后使用的环境不同。新建环境时应按最终环境核对整批请求。[packages.py 第 132 行](../../src/bioquorum/tools/builtin/packages.py#L132) · [packages.py 第 318 行](../../src/bioquorum/tools/builtin/packages.py#L318) |
| 15 | 用户停止正在装包的轮次时，研究任务会取消，但 uv 或 pixi 子进程可能继续改动环境；工具后续的锁更新和 kernel 刷新已被取消。 | 静态，子进程清理仅处理超时。应在取消路径终止并回收安装进程，并处理已改动的环境。[packages.py 第 187 行](../../src/bioquorum/tools/builtin/packages.py#L187) |
| 16 | 分叉会话无法把父会话下载的文件声明为计算输入，尽管文件内容、哈希和继承记录均存在。 | 离线，同一文件在父会话通过，在实际创建的分叉会话返回 `No recorded download in this session`。应在分叉点截断的历史中查询下载和暂存事件。[kernel.py 第 44 行](../../src/bioquorum/tools/builtin/kernel.py#L44) |
| 17 | 拒绝旧计划、批准并完成新计划后，审查仍可把旧步骤报告为“已批准但未完成”，产生 ERROR。 | 离线，使用生产证据构建器与 `PlanComplete` 检查。应按当前轮次、有效 plan ID、批准及放弃事件构建计划证据。[evidence.py 第 252 行](../../src/bioquorum/review/evidence.py#L252) |
| 18 | 工作台“修改计划”仅恢复问题和步骤，重新提交会丢失原轮的结构化附件与证据引用。引用备注可能仍出现在文字中。 | 静态，核对首次清空输入和修改后的恢复字段。应从原 `TurnRequested` 恢复附件 ID 和完整引用。[Composer.tsx 第 194 行](../../web/src/Composer.tsx#L194) · [Composer.tsx 第 277 行](../../web/src/Composer.tsx#L277) |
| 19 | 归档会话仍可启动审查、更改结论状态。接真实模型时还可能产生费用。 | 离线，回放项目的正常审查接口返回 HTTP 204，新增 2 个模型调用开始事件和 9 个结论状态变更。会改变记录的入口应校验活动状态。[controls.py 第 597 行](../../src/bioquorum/application/controls.py#L597) · [ADR-053](../adr/053-session-archive-and-restore.md) |
| 20 | 界面允许 12,000 字符的问题，服务端按整个 JSON 请求的 32 KiB 截断。中文用户会在字数限制内提交失败。 | 离线，11,000 个汉字外加一步计划返回 HTTP 400，同长度 ASCII 返回 202。应为合法 UTF-8 字段和结构化附件预留请求大小。[request_body.py 第 7 行](../../src/bioquorum/server/request_body.py#L7) |
| 21 | 使用 `bq egress` 时，客户端发完请求后即使服务端持续输出，仍可在约 90 秒后被断开。 | 离线，等比例缩短超时的双向流测试中，60 个计划响应块仅送达 11 个。两个方向共用任务组，一个方向闲置即取消另一个；应以整条隧道的活动判定空闲。[egress.py 第 44 行](../../src/bioquorum/server/egress.py#L44) |
| 22 | CLI 续接不存在的会话 ID 会正常生成回答，却留下无法从项目列表打开的事件流。真实调用还会产生难以从该项目追踪的费用。 | 离线，临时项目配本地模型替身走 `run_question`，返回码 0，生成 4 条事件，项目会话列表没有该 ID。应在调用模型前校验会话根事件、项目和活动状态。[runner.py 第 229 行](../../src/bioquorum/cli/runner.py#L229) |

## 修复前的验证范围

- 本机现有依赖下，默认后端测试 669 项通过。另跑 `tests/integration` 的离线集成测试，16 项通过、10 项跳过。前端单测 29 项通过，TypeScript、Pyright、Ruff lint 和 9 条分层契约通过。
- Vite 在临时目录构建，16 个产物与仓库分发目录逐文件 SHA-256 一致。独立运行 CI 所要求的 `ruff format --check .` 失败，涉及 `tools/builtin/packages.py`、`tests/e2e/serve_workbench.py`、`test_composer_controls.py` 和 `test_packages.py`。
- 运行验证使用临时项目、模拟材料及已有测试替身。本次未安装依赖、调用付费模型、跑整套浏览器端到端测试或验证 Linux 真机发布流程。问题条数表示本次所发现的缺陷，不代表未列路径均无缺陷。
