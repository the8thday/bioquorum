# 下一步（给回来的作者和任何 AI 协作者）

> 更新于 2026-12-07。v1.6 已确定全生命周期项目上下文的架构与开发顺序。每次会话结束时更新本文件，让它始终回答“现在做到哪了、下一步干什么”。
> 接手的 AI（Claude Code、ChatGPT / Codex……）先读 `AGENTS.md`，再读 `docs/DESIGN.md`、本文件、`ROADMAP.md`、`docs/ARCHITECTURE.md`、`docs/adr/`。

## 当前交接

**2026-12-07 · 全生命周期项目上下文已纳入产品与架构设计，v1.6 五项均待实现。** 目标是让单人负责人在新会话中查回目标、未结事项、CRO 承诺、收发回执和当前数据版本。研究线、材料更正、固定版本的科学决定及接手摘要是现有基础。首版先支持负责人用现有渠道收发，真实渠道按获得的授权单独验收。Tauri 桌面与团队部署分别顺延至 v1.7、v1.8。[产品场景](docs/PRODUCT.md) · [ADR-063](docs/adr/063-project-lifecycle-context.md) · [详细步骤](docs/post-1.0-roadmap.md)

**下一项工程工作是 1.6.1。** 先写离线测试，打开没有协作记录的历史项目，登记一项有负责人和期限的工作及一次变更。重建投影、重开项目，核对原约定、当前阻塞和下一步。保留原研究线中的材料、决定及证据等级。随后按编号开发简报、交接和评测。1.0 RC、机构实测、GPU 与已有模型盲评继续按各自原验收表跟踪。

**2026-11-30 · 已完成三项离线工程交付。** 1.4 工作端在派发前持久保存输入，启动请求失联后按原 ID 查询；仅在明确尚未派发时继续。1.3 盲评用 `--resume` 沿用同一批次，保留答卷、费用及无回执请求。1.5 的 Python SDK 已从候选 wheel 验证读取、提交、中断、交接和导出；先用[脚本示例](docs/demo-v1.5.md)从同一项目读出 3.0 和 8.0 AU，再用 CLI 和工作台打开。[SDK 验收](docs/release/v1.5-acceptance.md) · [作业恢复条件](docs/adr/062-compute-dispatch-recovery.md) · [盲评恢复操作](docs/research/v1.3-hypothesis-eval.md)

本轮交叉复查补了 23 个回归用例。盲评余额不足时保存已收答卷，评分时按冻结题目核对分母；远端暂存回执丢失后可确认取消，旧残目录和状态未明的作业保留原记录与资源预留。SDK 拒绝从拼错的路径打开上级项目，导出结束前持有项目锁，中断请求自身被取消时也会正确结束轮次。归档后的原回执仍可读取。

本机复验通过 906 项默认后端测试、19 项离线集成测试和 36 项前端测试。macOS 跳过 10 项 Linux 专属集成测试。10 条分层契约、Ruff、Pyright、源码包和 wheel 检查均通过。在复用现有第三方依赖的临时环境中，从新构建的 wheel 验证了 SDK、CLI 和工作台接手同一轮次，并逐一重开 v0.6 至 v0.12 的七份历史项目。验收脚本也会检查主进程和子进程导入同一个已安装 SDK。

当时列出的下一步现场验收为授权 GPU 主机和有预算的独立模型盲评，1.2.3 仍需机构环境。桌面启动与恢复在 12 月 7 日的路线调整后编号为 1.7.1。依赖清单未增加；本轮对 `pyproject.toml` 的修改用于 SDK 分层检查和打包，日常 `uv run` 仍会自动同步环境。

**2026-11-30 · 1.3.1–1.3.2 已完成本机工程验收。** 工作台可从研究线固定决定、证据截止点和可证伪预测，在材料更正后保留两版排序。三个隔离内核从不同版本原始 CSV 读出 8、5、12 ng/mL；重新打开并重放 104 条事件后，仍可追溯同名样本的不同依据。[直接读两版记录](examples/v1.3/revisions.json) · [复验步骤](docs/demo-v1.3.md)

**1.3.3 配对盲评等待真实输出。** 协议和预留题已冻结，开发 1 组、确认 3 组均已用固定回复跑通。真实执行使用协议指定的 OpenAI API 模型，需要可用凭据、获批费用上限及独立评审。项目设置中的模型辅助开关默认关闭。[盲评操作与边界](docs/research/v1.3-hypothesis-eval.md)

**1.4.1–1.4.4 已推进至后端实测条件。** 已接入 Linux GPU 工作端、SSH 固定命令、Slurm 调度及离线云预算契约。公开蛋白序列演练覆盖丢回执、进程重启、重复收取、Mol* 与导出；使用模拟调度和坐标。真实同机 OpenSSH 的认证与未就绪探测已经通过。下一次有获准 GPU 主机时，先按演示配置模型和权重跑同一任务，再按 SSH、Slurm、限额云依次签收。真实云提交保留关闭。[命令演示](docs/demo-v1.4.md) · [后端验收矩阵](docs/release/v1.4-acceptance.md)

**1.2.3 已有可配置现场验收器。** 只对明确授权的站点运行，在独立项目内核查指定修订与留存范围；机构实测数仍为 0。[只读网关验收器](docs/research/v1.2-institutional-gateway.md)

本机回归为 853 项默认后端、19 项离线集成、36 项前端测试及 19 组 Chrome 流程通过。macOS 跳过 10 项 Linux 专属隔离测试。9 条分层契约、Ruff、Pyright、工作台独立重建和发行包检查通过。1.0 RC 按原验收矩阵继续跟踪。仅增加了工作端命令入口，没有新增依赖；常规 `uv run` 会按项目元信息自动同步，本轮复验沿用现有环境。

**2026-11-29 · 1.2.1 和 1.2.2 已完成离线验收。** 三类来源在工作台按项目、样本与修订只读导入。LIMS 的 8 → 12 ng/mL 更正及随后撤回，均定位到使用对应版本的结论；同名独立样本为 5 ng/mL，固定决定保留初版依据。[操作演示](docs/demo-v1.2.md) · [合成研究包](examples/v1.2/program.zip) · [验收记录](docs/release/v1.2-acceptance.md)

1.2 本机回归共通过 793 项默认后端测试、18 项离线集成、35 项前端测试和 18 组 Chrome 用例。10 项 Linux 专属隔离检查在 macOS 跳过。

机构接入按项目启用。普通项目可以直接上传和登记本地材料，配置了机构来源的项目才显示相应入口。

**1.2.3 机构实测暂缓。** 目前没有可用的授权机构环境。待有合作机构提供只读环境后，再按实际接入的来源核对更正、撤权及导出范围。[条件与已验范围](docs/release/v1.2-acceptance.md#123-机构实测条件)

**2026-11-29 · v1.1.1–1.1.3 已在源码实现并实跑。** 从结论绑定固定方案，使用相同输入版本做独立内核比较，工作台可核对每个数的代码和运行，也可下载 HTML 和 JSON。打开[公开案例离线表](examples/v1.1/public.html)直接回看。在 GSE96583 上，最低检测基因数 200 → 800 改变了能否取 5,000 个条形码的决定；10% → 5% 的线粒体阈值无法在这两个文库中区分细胞。预留夹具四个变体均命中预期，含一个真实失败。包版本仍为 `1.0.0rc1`。[最短复验路径](docs/demo-v1.1.md) · [工程检查与范围](docs/release/v1.1-acceptance.md)

1.1 验收时默认后端 755 项、前端 33 项、Chrome 17 组通过。离线集成 18 项通过，10 项 Linux 专属隔离检查在本机跳过。9 条分层契约、类型和格式检查通过。

1.1 的科学判读与工作台观感留待作者复核。

1.0.1、1.0.3、1.0.5、1.0.8 继续按[发布验收矩阵](docs/release/v1.0-acceptance.md)跟踪。作者已确认近期数次使用 BioQuorum 做文献调研，具体反馈随使用逐步补充。[试用记录](docs/release/v1.0-author-trial.md)

2026-11-29，已按原编号修复基线 `00537da` 上的 10 项 P1 和 12 项 P2。[逐项对照及复验结果](docs/release/code-review-2026-11-29.md)覆盖证据绑定、材料更正、归档和权限、运行记录与研究包、项目装包和工作台。uv 的独立复算已在本机真实 Jupyter 验证。只有符合 pixi 锁、真实 kernel 环境、隔离及结果要求的计算才能获得复现认证。[ADR-055](docs/adr/055-environment-and-sensitive-records.md)

本机默认后端 724 项、离线集成 18 项、前端单测 31 项、真实 Chrome 端到端 16 组均通过。9 条分层契约、类型和格式检查通过。Linux 专属的 10 个隔离用例仍需在可用的 bubblewrap 环境复验。安装器的依赖求解与失败分支用替身验证，未向公共仓库下载软件包或调用付费模型。旧事件和此前交付的副本保留原内容。常规 `uv run` 会根据更新后的依赖声明自动同步，本次使用 `UV_NO_SYNC=1` 和已有依赖运行检查。

2026-11-26，完成受控项目隔离环境装包工具 `install_packages`（[ADR-054](docs/adr/054-isolated-package-install.md)）：
- 新增 `tools/builtin/packages.py` 并注册进 `BUILTIN_TOOLS`：`permission=NETWORK`、`classification_floor=PUBLIC`、`output_trust=UNTRUSTED`，严格白名单校验包名（拒绝 URL、路径与参数注入）。
- 项目内自动查重（按 PEP 503 / R 包名归一化），已安装的包直接跳过不重装；Python 默认项目在 `<project>/.bq-env/` 下由 `uv` 管理隔离 venv 并写出 `requirements.lock`（SHA-256 记入 `env_lock_hash`），R 包及 pixi 项目由 `pixi` 管理 `.pixi/` 与 `pixi.lock`；底层全局下载缓存跨项目复用。
- 安装完成后自动更新 `ctx.env_lock_hash` 并经 `KernelManager.replace_factory()` 重启会话 kernel；`.bq-env/` 挂载为沙箱只读目录，随项目目录移入回收站或清理，不残留孤儿环境。

2026-11-26，完成会话归档与恢复（[ADR-053](docs/adr/053-session-archive-and-restore.md)）：
- 后端：单条会话不做物理删除以保护事件不可变性、分叉血缘、研究线引用及费用/审计记录；`core/events.py` 新增 `session_unarchived` 事件（同步更新 `docs/ARCHITECTURE.md` §5.3），`storage/projections/handlers.py` 恢复会话投影为 `active`；`application/controls.py` 按最近归档/恢复事件判定状态并提供幂等 `unarchive()` 与 `archived_sessions()`；`application/record.py` 快照返回 `archived` 字段；`server/app.py` 在 `GET /api/sessions` 新增 `archived_sessions` 并提供 `POST /api/sessions/{sid}/unarchive`。
- 前端：`web/src/SessionSearch.tsx` 在侧栏会话列表每行右侧提供统一的 `⋮` 操作菜单（`Rename`、`Copy link`、`Archive` / 已归档项为 `Restore`、`Copy link`），并在列表底部增加默认折叠的 `Archived (N)` 分组；`web/src/App.tsx` 支持打开已归档会话并在顶部显示归档提示条与恢复按钮，同时隐藏已归档会话的提问输入框。已重建随包前端并补充前后端单测。

2026-11-25，完成输入区分级权限模式选择器与会话权限记录归位（[ADR-052](docs/adr/052-permission-modes.md)）：
- 后端：`core/events.py` 升级 `turn_requested` 至 v6（新增 `permission_mode: "ask" | "auto" | "full" | None`，兼容旧事件），`policy/permissions.py` 支持显式 `revoke()` 优先拦截通配授权，`application/controls.py` 按模式构造每轮权限策略（`ask` 逐项询问；`auto` 在 `public` 项目自动允许只读公共数据库与网络查询、并在计划外操作/写操作时仍询问；`full` 自动允许所有受支持工具）且始终不可绕过数据分级、内核沙箱、下载 IP 绑定与项目显式撤销。
- 前端：`web/src/Composer.tsx` 将底部栏原有的只读 `Permissions` 浮层替换为紧凑的 `Permission mode` 分级选择器（`Ask` / `Auto` / `Full access`，默认 `Auto` 并沿用会话上一轮模式）；`web/src/App.tsx` 将完整的会话权限记录、项目默认授权与 `Reset session grants` 移入会话标题右侧的隐藏操作菜单（`⋯` → `Permissions`）。已重建随包前端并补充前后端单测（后端 653 项、前端 27 项、9 条导入契约、Ruff、Pyright 全部通过）。

2026-11-25，更新 [docs/DESIGN.md](docs/DESIGN.md)，将 **Agent first** 明确列为与“可核验的研究记录”同等重要的两大开发思想；并完成第一批 P0 正确性与安全边界修复：
- `policy/secrets.py`：修复 JSON/带引号键值对的密钥脱敏绕过漏洞，并补充 GitHub（`gh*`、`github_pat_`）、HuggingFace（`hf_`）、AWS（`AKIA...`）、Google API Key（`AIza...`）与 JWT 脱敏规则。
- `tools/invoke.py`、`agent/loop.py`、`agent/literature.py`、`tools/runs.py`、`application/research.py`：取消任务时改用纯同步事务 `refuse_pending()` 原子补齐所有未决 `ToolCallFailed` 事件（消除 `CancelledError` 恢复块内 `await` 导致的孤立调用风险），并在取消运行中的 kernel 时通过 `asyncio.shield` 显式触发 `kernel.interrupt()` 与内核释放。
- `agent/loop.py`：中断恢复（`resume_events`）时豁免 `python_execute`/`r_execute`、只读工具及 `research_coverage(action="inspect")`，允许重启内核后重建前置变量与状态检查，同时继续阻止非幂等外部副作用重复执行。
- `agent/compaction.py`、`agent/context.py`：修复 `conversation()` 的 `latest_user` 未受 `through_seq` 约束的问题；自动压缩优先在当前活跃轮次的 `UserMessage` 之前切分，避免重复 `latest_user` 并保留本轮可引用工具原文。
- `tools/builtin/download.py`、`models/chatgpt_plan.py`、`server/accounts.py`、`server/app.py`：直接下载改用 `_PinnedTransport` 绑定已校验公网 IP（保留 `Host` 头与 TLS `sni_hostname`）消除 DNS Rebinding 窗口；`chatgpt_plan.verify_identity` 与 `disconnect` 统一透传 `outbound_proxy` 与 `trust_env=proxy is None`。

2026-11-22，补齐 HTML 产物右侧沙箱交互预览（`catalog.py`、`server/app.py` `/preview/html`、`web/src/viewers/Html.tsx`），并将模型生成的 `sandbox:/...` 本地文件链接解析为可点击预览链接；本轮产物卡片紧跟回答正文下方展示并带独立下载按钮；修复未开启 `Follow-up references` 时划词不弹追问框的问题（默认退回引用块带入输入框）。已重建随包前端。

2026-11-22，工作台 UI 整体升级与输入区控制（[ADR-051](docs/adr/051-composer-controls.md)）已在本地完成并通过作者观感复核。输入区改为桌面 Agent 风格的单行工具栏：附件、`Plan` / `Literature` 模式切换、会话权限浮层（展示项目默认授权、本会话已允许项及一键重置）、模型选择、推理强度（`Default` / `Low` / `Medium` / `High`，按模型能力自动显示）、圆形发送按钮及 Enter 发送 / Shift+Enter 换行；新一轮默认沿用本会话上一轮的模型与推理强度。权限请求卡片提供 `Allow for this session`、`Allow once`、`Deny` 三项，会话授权从事件日志重建并支持 `session_permissions_reset` 事件撤销，不放宽分级与沙箱边界。侧栏 **+ New session** 改为免弹窗直接进入空白提问页并在首轮提问时自动生成会话标题；同步修复侧栏 `Manage projects` / `New project` 对齐、项目设置弹窗表单排版、首页启动台居中布局、正文引文胶囊收敛、未核验引用胶囊（`[s1 · unverified]`）与行内斜体渲染，并在右上角 Workbench settings 和 Project settings → Models and roles 中补齐完整的模型与账号配置入口。已重建随包前端并补充前后端单元测试。

2026-11-22，项目设置、模型账号、Public 检索及回答阅读的上一批修复已推送至 main（d3c7766）。本地完成 [v0.1–v0.12 工作台功能对照](docs/workbench-capabilities.md)。侧栏 Research tools 从项目设置读取数据库、R 内核和研究机制状态，可进入项目配置、研究线和会话面板。快速设置可显式选择用于独立文献检索的工具，在问题旁发起检索；项目设置可查看专家配置，模型页展示四个角色及最新评测结果。Public 项目可按回答选择在线核验已记录的文献编号。默认后端 640 项、前端 23 项、9 条导入契约、Ruff 和 Pyright 通过。浏览器复验覆盖项目设置、引用、布局、扩展、覆盖台账、双语言证据、材料更正、专业查看器、后台收件箱和研究包下载；合成样本的真实 Python 重跑得到原记录的 68 个细胞。本轮未调用付费模型。

2026-11-22 Public 项目检索与回答阅读修复。已定位旧项目改为 Public 后未获得论文与试验检索工具的原因。没有显式开关的 Public 项目按当前分级提供工具；离线示例、最小配置和自定义评测工具集保留原范围。临床试验检索带回主要终点及结果发布状态，按 NCT 编号可读到首个已报告主要终点的分组、单位和分母。用 IL-11 在临时项目通过真实工具调用查到论文摘要、肺纤维化试验状态和甲状腺眼病试验分组结果。回答正文显示可点击的简短链接，未绑定项按回答折叠一次。已通过后端 638 项、前端 23 项及项目分级、阅读和引用的浏览器回归；本次没有调用付费研究模型评测回答质量。[ADR-050](docs/adr/050-public-research-default.md)

2026-11-22 工作台支持从侧栏直接改会话名（可编辑未选中的会话），项目、聊天与模型设置保存成功后自动关闭，共用弹窗支持点击背景关闭。项目详情可更改已有项目分级，后续路由、工具和内核使用新分级。重启和投影重建保留修改，过去记录的请求和材料保留当时分级。公共数据库可在 MCP connectors 内启用。[ADR-049](docs/adr/049-project-reclassification.md)

2026-11-22 首次检索反馈。工作台新建 Public 项目会提供内置公共数据库工具，已有项目可在 MCP connectors 面板启用或关闭。保留项目分级、权限确认及用户级开关。Skills 面板列出 10 个随包工作流，支持逐个启用。新增 skill-creator、literature-record-lookup、pdb-record-lookup。临时 Public 项目通过实际工具调用，对公开示例检索到 5 篇文献、5 条试验记录并读取一篇摘要。Chrome 已验证随包 Skill 的启用和项目管理，默认后端 636 项和前端 22 项测试通过。[扩展管理](docs/adr/036-project-extension-library.md)

2026-11-22 工作台首次使用反馈已在本地实现。新建项目可填 Instructions，首页可查看，项目设置可改名、修改或清空说明，后续研究与计划读取当前版本。侧栏项目选择器下保留 Manage projects。工作台创建的项目可在管理列表或项目设置中删除。同名项目按创建时间、短编号和会话数辨认，可从回收站恢复。[ADR-047](docs/adr/047-project-lifecycle.md)

侧栏 Models & accounts 支持按角色添加服务商模型 ID、自定义 OpenAI 兼容端点及 API 格式。选择 OpenAI API key 会读取当前连接可见的完整模型目录，长列表可筛选，目录读取失败时可重试或手填 ID。已配置的项目模型与回退选项单独收起。首页分别显示模型和运行进程检测到的 Key 状态。ChatGPT plan 使用官方 OAuth，可在用户授权后读取账户模型目录并通过 Responses API 发起研究。离线测试覆盖签名校验、授权码交换、模型目录、流式工具调用和撤销。真实账户授权、套餐可用性及 Linux 部署待作者试用。默认后端 634 项、前端 22 项、9 条导入契约通过。Chrome 验证了创建和修改项目、配置模型、两处删除入口、回收站恢复、首次使用与响应式布局。[ADR-048](docs/adr/048-model-connections.md)

**v1.0.0rc1 已可从源码开始一周真实项目试用。** 1.0.2 兼容性、1.0.4 文档站、1.0.6 评测报告和 1.0.7 本机安全复查已有记录。v0.6–v0.12 七份历史项目升级和四个离线案例均通过。README 页首居中展示 280 × 55 的横排字标，抗体 Q 图标与项目名在同一幅矢量图中居中对齐，项目介绍已加粗。TYK2 演示封面取自带抗体 Q 图标的工作台，点击封面可播放原录屏。正式 TableQA 得分 28/32；作者给本批 50 美元总上限，82 次 OpenAI 请求的项目账本占用 1.202919 美元。原始事件及评分在本机 `evals/results/v1/tableqa-official/`。[验收矩阵](docs/release/v1.0-acceptance.md) · [案例与录像](docs/demo-v1.0.md) · [评测报告](docs/research/v1-evaluation.md)

剩余工作由实际条件决定。1.0.1 保留作者科学签收、Claude Code 通过 MCP 调用计算和文献工具后对同一会话回答执行 `bq review`、跨物理机器重跑以及已明确延期的 Linux Ollama 专项。场景 B 和 HER2 已签收。1.0.3 的候选 wheel 已本地启动，发行流水线的干净安装与 Docker 镜像验收待运行，PyPI 名称、权限和对外发布由作者处理。1.0.5 的完整演示还需同一案例的锁定 Linux 盲重复与第二台物理主机。1.0.8 待作者选择一项真实工作连续试用一周。[一周记录](docs/release/v1.0-author-trial.md)

本次候选复验覆盖 625 项默认后端测试、22 项前端单测、9 条导入契约和三个工作台浏览器流程。macOS 集成测试 18 项通过、10 项因 Linux 条件跳过。Ruff、Pyright、候选包校验和工作台 HTTP 启动通过。RC1 打包复核补齐了新 Logo 的源码包清单和离线手册资源，发行烟测也检查工作台通过 HTTP 提供 SVG。录像导出的原包与异机重跑方法已放在[演示页](docs/demo-v1.0.md)。

2026-11-22，按作者观感选定 B1 版品牌图标（放大镜 Q + 经典重轻链 IgG 抗体与青绿靶点），已落为矢量组件 `web/src/BrandMark.tsx` 和独立 favicon `web/public/logo.svg`，接入顶栏、`Findings` 标识、HTML favicon 与 `server/app.py` 静态白名单，并重建随包前端。本地复验：默认后端 625 项、前端 22 项、9 条分层契约、Ruff 检查与格式、Pyright 全部通过；前端独立重建与随包文件逐字节一致。

## v1.0 开工前的主线复核

2026-11-22，完成 `84d6615` 复核发现的两项收尾修复。图查看器在捕获指针前记录按下的样本，Chrome 已验证单击引用样本 a、点击空白清除选择，以及拖框引用样本 b 后重算。HER2 的 CI 步骤从仓库内固定数据生成临时项目，显式指定该项目后执行浏览器测试，本地已从空目录跑通。

本次本地复验：默认后端 602 项、前端 20 项、9 条分层契约、Ruff、Pyright 全部通过；前端独立重建与随包文件逐字节一致。路线图下一项为 1.0.1，v1.0 的工作由另一任务继续。

2026-11-22 完成 v0.10–v0.12 合并后的路线图与代码复核，修复了以下问题并补齐回归测试与随包前端重建：`web/src/Settings.tsx` 将 `domain_skills` 纳入 `minimal`/`custom` 配置切换规则以与 `workspace.py` 一致；`web/src/viewers/Molecule.tsx` 消除 RDKit Worker 的 `onmessage` 竞态；`web/src/viewers/Figure.tsx` 拖框选点补齐 `setPointerCapture` 与 64 点上限提示；`web/src/App.tsx` 按分页窗口过滤正文内的产物链接组；`.github/workflows/ci.yml` 补齐 `BQ_TEST_MATERIALS`、`BQ_TEST_SCENARIO_D`、`BQ_TEST_HER2`；`application/program_lineage.py` 改用含祖先历史的 `store.history` 解析分叉会话继承结论，并对未归属父会话的继承结论返回空材料列表不再 404；`provenance/program_lineage.py` 避免同运行图的重复计数；`runtime/values.py` 的 `bq.figure_points` 拒绝布尔与非有限坐标；`agent/prompts.py` 在 `kernel_instructions` 中补充图点映射与序列注释伴随文件约定；`application/tasks.py` 在轮次结束与恢复时清理陈旧权限等待；`agent/literature.py` 通用子任务改用中性文案；`server/app.py` 启动恢复先收口中断子任务再结束父轮次；`skills/specialists.py` 对齐符号链接祖先校验。

本地 `main` 工作区已整合主线复核修复（`5cac00a`）与 v0.10（`9bb81f2`）、v0.11（`255bf33`）、v0.12（`d0cb490`）。v0.7–v0.12 的 46 项工程任务均已勾选。下一步为 1.0.1：按路线图 §1 逐项核对早期发布和科学验收，场景 B 以 v0.9 的作者验收为准。v0.10 的真人接手者可以查看完整材料，单靠摘要接手仍待实测。v0.10–v0.12 的本机研究项目、模型输出与历史费用账本已复制到主工作目录的 `evals/results/v10`、`v11`、`v12`，复制时已逐文件核对内容。这些目录由 Git 忽略；两个演示项目均已通过主工作区的 CLI 打开。

主工作区复验：默认后端 597 项、前端 20 项通过；集成测试 18 项通过，10 项依赖 Linux bubblewrap 的用例在本机跳过。9 条分层契约、Ruff 检查和格式、Pyright 均通过。18 条浏览器流程通过，含材料更正、HER2、双语言证据、查看器、服务中断恢复和万事件会话分页。后台恢复本次按短间隔复跑；一小时场景的历史记录见下节。

前端由合并后的源码重新构建，第二次独立构建与随包文件逐字节一致。wheel 与源码包均通过发行检查。相对旧主线的 Git 空白提示仅见于两份第三方查看器构建产物和随包许可文件，与 v0.12 分支字节一致。随后已创建本地合并提交 `bac3121`。

## v0.12 分支验收记录

基线为 v0.11 提交 `255bf33`。分支 `feature/scale-v012` 已实现 0.12.1–0.12.6。后台任务、项目待办、受限并行子任务与专家、角色评测与回退、万事件会话分页已接通。已完成一小时关闭浏览器并重启服务的工程验收，保留两份子任务证据与一次真实计算。默认测试 587 项、前端测试 20 项通过。[工程验收](docs/release/v0.12-acceptance.md) · [操作演示](docs/demo-v0.12.md)

真实 OpenAI 对照共 18 个会话。修正参数模式后，三道新题的直接、普通并行和专家组各命中 6/6 项，直接组最快。继续按需启用子任务和专家。5 美元总授权的共享账本占用 0.348597 美元，含两笔未核销预留。[开关评测](docs/research/v12-scale.md)

0.12 已在本地分支 `feature/scale-v012` 提交。路线图下一项为 1.0.1 遗留验收。

## v0.11 交接

当时的分支 `feature/viewers-v011` 从已验收的 v0.9 基线开发了 **0.11.1–0.11.7**。表格、样本点、序列、结构、小分子、基因组轨道和报告行段可随选区继续追问。Mol* 随包按需加载，支持 PDB/mmCIF 链和残基引用。百万行表格、两种内核的点映射、真实 Python 重算与浏览器回放均已验证。[工作台演示](docs/demo-v0.11.md) · [工程验收](docs/release/v0.11-acceptance.md)

四个领域 Skills 各有 3 道留出题，实际取得 24 份 OpenAI 最终回答。关闭与开启各答对 12/12，开启组每题均实际打开对应 Skill。项目账本累计 0.041150 美元，本轮授权上限 2 美元。运行证据保存在本工作区 `evals/results/v11/`。[评测协议和逐题结果](docs/research/v11-domain-skills.md)

**0.11.8 已接入 v0.10 完成提交 `9bb81f2`。** 作者选定曲妥珠单抗–HER2（1N8Z）。真实内核算出 14 个 Fab 残基与 17 个 HER2 残基的 32 对近邻（≤4 Å），已核对原论文和另一文件格式的重算结果。浏览器完成序列、结构、引文和研究线交接验收。本地项目位于 `evals/results/v11/1n8z`。作者于 2026-11-22 确认[科学验收通过](docs/research/v11-scenarios.md)。v0.11 八项路线图任务均已完成，下一项是 0.12.1 后台任务。

## v0.10 收尾记录

v0.10.1–0.10.7 已实现并通过场景 D。可以在工作台登记更正表，查看受影响的计算、图、结论、决定及导出包，在新会话重算，或从接手摘要跳回证据。合成示例中更正前后的对照组均值分别为 3 AU 和 8 AU。已有演示项目位于本地 `evals/results/v10/demo`。[工作台演示](docs/demo-v0.10.md) · [工程验收](docs/release/v0.10-acceptance.md)

跨会话工具默认关闭。相同模型的四道留出题，关闭时答对 1 道，开启时答对 4 道；保守费用合计 0.042860 美元（含开发题）。[评测与用量](docs/research/v10-program-context.md)

**0.10.8 已完成。** P01 先用 BioQuorum（18 分 50 秒），再用通用 Codex（4 分 53 秒）；两组均为 5/5，同为 GPT-6.1 Sol。原始输入、两组重算产物、模型及时间均已核对。正式结果和顺序效应见[第二天对照](docs/research/v10-day2-comparison.md)。

## v0.9 收尾记录

2026-11-22 完成 v0.8 / v0.9 路线图与代码复核，修复了以下问题并补齐回归测试：`negative_search_scope` 不再掩盖同条结论的绑定失败或 `ERROR` 级审查发现，并支持列表型查询参数；跨语言同名值冲突检查不再被系统绑定退回消息重置；`execute_run` 归一化声明输出路径、在去重前解析观测路径并将落盘校验收进会话锁；`skills/loader.py` 兼容不可列目录的祖先路径；分叉会话回答父会话澄清可正确记 `clarification_answered`；`minimal` 配置保持精简系统提示；补全 R 引用语言字段与提示词、修正设置页评测链接并重新构建随包前端；格式化 `tests/integration/test_r_kernel.py` 并将 `BQ_TEST_BILINGUAL` 加入 CI。默认后端测试 534 项、9 条分层契约、Ruff 检查与格式、Pyright、前端 14 项单测及构建一致性均通过。

v0.9 工程验收和场景 B 科学验收均已通过。两个真实内核在同一会话分析 GSE96583，8 名供者、5,140 个预过滤基因，其中 2,896 个满足 BH 调整后 p 值 ≤ 0.05。Linux 研究包已在未装 BioQuorum 的干净断网容器重跑，严格输出和环境匹配。供者数的真实模型 R 盲重复亦匹配。两道开发题已有实际 OpenAI 回答、审查结果和逐项核对。[工程验收](docs/release/v0.9-acceptance.md) · [科学记录](docs/research/v09-r-kernel.md)

作者于 2026-11-21 确认 0.9.6 的科学口径。当时路线图下一项为 0.10.1 研究线的数据模型。数据、原始会话、事件和可重跑的研究包均已留在本地，按[演示](docs/demo-v0.9.md)可直接查看。macOS 与 Linux 的完整精度 CSV 哈希有差异，两个平台的入选基因完全一致。提交与推送由作者决定。

## v0.8 收尾记录

**v0.8 已完成本地验收。** 最后六个确认会话全部完成，与原基线逐题命中相同的 14/16 项。新项目默认使用证据绑定，研究者可切换最小配置或自定义开关。当前付费工作已结束；共享账本占用 $51.077508 / $52，含旧预留 $13.152662。基线完成 60/60，九个开关的消融完成 128/200 个配对。另组六题的盲评分已锁定。详细数据见[推荐配置](docs/research/v08-profile.md)和[验收记录](docs/release/v0.8-acceptance.md)。

本地提交包含 v0.8 的代码、随包前端、评测协议与验收报告，以及 v0.7 工作台后续修正。逐题运行目录和费用账本保留在本机。当时的下一步是 ROADMAP 的 0.9.1。

## v0.8 历次运行记录（历史快照）

17:02 快照：126/200 个成功同题配对，0 个未完成结果，74 个无最终记录。账本累计已用或预留 $49.734935，含旧预留 $12.739264。 原进程仍在运行。

17:01 续跑核对：原进程仍在，成功消融 125/200，与同题基线逐项匹配。未完成结果 0，无最终记录 75。账本占用 $49.226991 / $50，含旧预留 $12.739264。原先四项连接失败已补齐。完整基线及 15 个 coverage 会话的空返回已离线复核，见[范围检查](docs/research/v08-negative-scope.md)。

16:35 复查后，消融已停止。88/200 个完整配对，4 项连接失败，108 项无最终结果。共享账本占用 $39.668747，含两笔旧预留，余 $10.331253。输入计数连接错误已补 5 秒、15 秒退避重试；在带原凭据的终端用下方同一条消融命令续跑。

16:30 消融进程已退出。C-28 first_pass 输入计数读取超时。88/200 个完整同题配对，1 个失败，111 个无最终结果；账本占用 $39.450316，含旧预留 $12.739264。已为免费计数增加有限超时重试。作者可在原终端执行 `uv run --no-sync python evals/run.py --profile ablations --split heldout --max-usd 50 --retry-incomplete`。本次停止安排后续检查。详细分母及触发率见[消融报告](docs/research/v08-profile.md)。

0.8.8 已锁分揭盲。作者确认 32 个逐项评分，A-30 Y 的研究设计项从 0 改为 1。六题覆盖合计 BioQuorum current 12/16、Codex CLI 7/16；按题 3 胜、2 平、1 负。结论边界、费用和计时口径见[第一天对照](docs/research/v08-day1-comparison.md)。

2026-11-21 16:01 核对时，基线已完成 60/60 个会话、30/30 对题目。消融已完成并与同题 current 配对 70/200 项，已落盘未完成 0 项。两阶段本地账本累计已用或预留 $35.587849，含保留的两笔旧预留 $12.739264。 原终端已自动切换为四路消融。

作者接受现有界面作为 0.7 的交付版本，工作台以 `0.7.0.dev0` 开发预览收尾。阅读[演示](docs/demo-v0.7.md)可复走流程，[验收记录](docs/release/v0.7-acceptance.md)列有测试结果和覆盖范围。左右栏调宽与图表并排阅读的设计见 [ADR-037](docs/adr/037-result-reader.md)。

作者已确认 v0.8 三组共 90 题的科学口径，将本次 OpenAI 评测累计上限从 20 美元提高到 50 美元。20 美元阶段留下基线 9 个完整会话、消融 30 个完整会话，基线与消融各有一个中断会话。使用原终端、原账本、`--max-usd 50 --retry-incomplete` 先续基线再续消融。开发集每组 20 题，留出集每组 10 题。两臂共 60 个研究会话。保留 `evals/results/v08/` 的逐题记录与累计预算账本；重新运行基线时会跳过已有记录。结果见[基线协议](docs/research/v08-baseline.md)。

覆盖台账、否定范围检查、首轮判断和三类内置 Skill 已接入工作台。四道旧题的漏项已按实际检索事件[分类](docs/research/v08-retrieval-diagnosis.md)。接下来收齐[开关消融](docs/research/v08-profile.md)，复核局限后再决定推荐配置。六项[第一天对照](docs/research/v08-day1-comparison.md)已完成。[v0.8 验收记录](docs/release/v0.8-acceptance.md)列出已验证部分与开放项。

2026-11-21 15:18 已从原始记录核对 20 个已形成的同题消融配对，模型、题面、评分协议和组学输入均一致。作者现在可以用[六张任务单](docs/research/v08-day1-tasks.md)独立跑通用 Agent 组。六份通用 Agent 原文收在本地 `evals/results/v08/day1/general-agent/q-*.md`，目前已备好填写模板。B-29 工具桥已实测可经沙箱 Python 读取数据表头。

2026-11-21 15:31 作者已在原终端重启，实测四个基线会话同时启动。15:33 核对时已完成 45/60 个基线会话，其中靶点、组学各 20/20，综述 5/20。若基线成功退出，原命令会自动四路续跑消融。两阶段共用原账本。

新开发集评测和 OpenAI 实模型测试默认用 GPT-6.2 Sol。正在进行的 v0.8 留出集基线和配对消融固定使用 GPT-6.1 Sol。开发集按模型分开保存结果，所有 v0.8 评测共用累计预算账本。

2026-11-21 15:49 通用 Agent 对照先尝试 q-A-29，尚未形成有效结果。指定 GPT-6.1 Sol 的全新 Codex CLI 会话可以启动，题目 stdio MCP 在宿主环境已完成握手并列出工具；实际两次 `search_papers` 调用均被启动配置中的 `approval_policy = "never"` 拒绝。更早一次尝试误关闭 Code Mode 宿主，也未取得工具资料。两次均排除，不计入科学评分；第二次回答原文与用量已保存到本地 `evals/results/v08/day1/general-agent/q-A-29.md`，调用错误和首次尝试原文另存同目录。费用与订阅额度折算未知。按作者的失败停止条件，其余五题未启动；后续先解决该题 MCP 调用审批，再用全新会话重跑，不能把现存失败原文算作完成。

2026-11-21 16:02 上述审批问题已解决：本次原生 Codex CLI 运行改为 `on-request` 与 `--approve-for-me`，不修改全局设置，保留其他搜索、本机执行、记忆和插件关闭。q-A-29 在全新 GPT-6.1 Sol 会话重跑并保存成功后，已顺序完成剩余五题。六题在 15:53–16:01 形成独立回答，均仅接收各自英文题面并使用对应题目 MCP。已机械核对六个会话 ID 不同、题面一致、全部资料或数据调用来自 `day1` MCP、六份保存正文与原始输出逐字一致。原文索引为本地 `evals/results/v08/day1/general-agent/README.md`，每题另存 `.run.json` 及原始事件。q-A-29 前两次失败原文和用量单独归档，不计入有效结果；费用、计费渠道、订阅额度折算和自动审批单独用量未知。六份原文已收齐，科学评分尚未进行。

## 此前各步记录

v0.0 至 v0.6 的代码已完成。2026-11-20 做了设计复核，只改了文档，没有改代码：

- DESIGN.md：判断⑤改为"交得出去，接得回来"；新增⑨"覆盖先于结论"和⑩"记录要比对话活得久"；③补充推荐配置和对照。"抗体推到 PCC"定为宣传语和长期试金石，不限定产品范围。
- 新增 ADR-028 至 032：Agent 先调查、前端改为组件化工程（取代 ADR-021 的前端部分）、覆盖台账、研究线、推荐配置与两天对照。
- ROADMAP.md 重写：v0.7 工作台重做 → v0.8 覆盖 → v0.9 Python 与 R → v0.10 研究线 → v0.11 查看器与领域工具 → v0.12 长任务与并行 → v1.0。每一步有编号、涉及的包、新事件和验收；第 0 节是执行规则。
- PRODUCT.md 升到 v0.5，ARCHITECTURE §6.9、§10、§11 同步。

**0.7.0 已验收。** React 工作台的 5 项组件测试、TypeScript 构建和 3 条浏览器流程通过（metformin、项目笔记冲突、真实计算重跑与下载）。旧入口已删除。两个空目录构建结果逐字节一致；wheel 解包后在无 Node 的 PATH 下能启动并读取界面和离线项目。后端 432 项通过，26 项按标记排除，9 条导入契约、Ruff、Pyright 通过。构建产物已在工作区，提交由作者决定。

**0.7.1 已验收。** 浏览器连续三轮追问、停止等待权限的轮次、改问、刷新一致、改名、按问题搜索、归档后读取原记录通过。后端 433 项通过，9 条契约、Ruff、Pyright、5 项组件测试和 4 条浏览器流程通过。

**0.7.2 已验收。** 输入框选择本轮 worker，按项目分级显示可选项；选项随请求写入事件，v1 事件有升级函数。回答按成功调用的 ID 显示实际模型。离线测试覆盖跨家族 thinking 的保留与丢弃、不可选模型的请求拒绝、计划中的模型选择、旧事件读取。浏览器已在同一会话切换模拟 OpenAI → DeepSeek → OpenAI，并核对回答上的模型。后端 435 项、9 条导入契约、Ruff、Pyright、5 项组件测试均通过。

作者在已配置的终端实测 OpenAI → DeepSeek → OpenAI，报告 `1 passed, 2 deselected in 33.52s`。0.7.3 已验收：三层用量按成功调用计数，未知价格单列，子任务计入所属轮次。CLI 与 HTTP 数据一致。后端 436 项、6 项前端测试、4 条浏览器流程和全部静态检查通过。0.7.4 已验收：实测手动压缩后对话估算下降，下一轮读取摘要，同一旧结论的证据原文完整；选中模型窗口、摘要和分叉入口已接入。437 项后端测试、6 项组件测试、4 条浏览器流程、静态检查通过。

**0.7.5 已验收。** 项目设置可从侧栏打开。浏览器实测开关保存并刷新，CLI 使用相同事件覆盖 TOML，重建后保留。模型角色、费率、窗口、预算和权限撤销经过重开项目测试。页面只显示环境变量名称及工作台进程看到的 set / missing。439 项默认后端测试、6 项前端测试、4 条浏览器流程、9 条导入契约、Ruff、Pyright 通过。连接器重连的外部可用性取决于本机配置。下一步是 0.7.6 选中内容继续问。

**0.7.6 已验收。** 真实 OpenAI 对照中，打开引用后开发集 1/1、留出集 2/2 同时指出正确算法与列名，关闭时三题均回答无法判断。默认测试、四项后端检查、六项前端测试和五条浏览器流程通过。见 [追问对照](docs/research/v07-references.md)。下一步是 0.7.7 文件与产物。

**0.7.7 已验收。** 工作台上传 CSV 后，真实 Jupyter kernel 读两行计数得到 7；从答案查看计算时，输入哈希与上传字节一致。已验证分页、版本、项目分级、会话作用域和 notebook 导出。四项后端检查、组件测试及六条浏览器流程通过。下一步是 0.7.8 首次使用。

**0.7.8 已验收。** 浏览器已覆盖没有 worker、kernel 隔离不可用、MCP 重连失败三种状态。从未配置模型的项目进入离线示例可得到带证据的结果；示例记录与原项目独立。下一步是 0.7.9 验收与文档。

v0.3 至 v0.6 欠的验收列在 ROADMAP 第 1 节，统一在 `1.0.1` 收口，能提前做的随时做。下面是此前各次会话的记录，保留备查。

v0.6 当时以 `0.6.0.dev0` 开发预览为入口，列出实测研究场景，并链接到[私有部署验收清单](docs/release/v0.6-acceptance.md)。

## 2026-11-20 Linux 服务器验收（Ubuntu 24.04，bubblewrap、pixi 0.84.2、Docker 29.1）

作者把 v0.2–v0.6 的代码 push 后，在服务器上做了留给 Linux 的验收。实际模型调用都用 OpenAI（AGENTS.md 已写明优先 OpenAI）。

- **v0.4**：在真实 bwrap kernel 和锁定的 pixi 环境里，同一结论走完 `unverified → grounded → reviewed → reproduced → replicated`。研究包在独立目录和不含 BioQuorum 的 Debian 12 容器里都重跑成功。公开基准四题实跑 4/4（只说明流程跑得通）。独立物理机器和跨操作系统的研究包重跑还没做。见 [v0.4 验收](docs/release/v0.4-acceptance.md)。
- **v0.5**：远程视觉模型通过（开图 3/3 对，关图 3/3 回答看不到图）。四道靶点题用 GPT-6.1-sol 复测，检索、绑定和审查都明显改善，科学覆盖仍不完整（AI 初查各约 3/5）。见 [v0.5 验收](docs/release/v0.5-acceptance.md)。
- **v0.6**：Linux 上的隔离 MCP 进程、HTTPS 代理真实往返、Docker 镜像构建和烟测都通过。容器里没有 kernel 隔离（宿主机限制了非特权用户命名空间），confidential 项目会正确拒绝。见 [v0.6 验收](docs/release/v0.6-acceptance.md)。
- 实跑发现并已修复：`import bq` 报错；盲重复的 run 没记锁摘要；v0.4 示例环境缺 pandas（失败的 import 让 kernel 链不能用于重复，这条规则没放宽）。新增 Linux MCP 隔离集成测试、远程视觉评测、公开基准执行脚本；TableQA 改为上游的选择题形式。

## 本次独立审查修复

CLI 与工作台共用项目锁，重放继承隔离策略，审查限制和导出材料缺口可追溯。GSE96583 两个文库的 MT UMI 均为零，已按文库标记不可评估。实现决策见 [ADR-027](docs/adr/027-review-and-replay-integrity.md)。Linux/Docker、第二台机器、外部视觉语言模型和作者发布验收继续按对应版本清单推进。

工作台改用自然史期刊版式，入口为原创放射虫风格插画，证据抽屉保留原文和计算回溯。可用离线 metformin 示例验收桌面和手机观感。

## 目前进度

**v0.5 主功能已经实现。** 第一批是项目 Skills 按需加载和跨会话笔记。Skill 只先加载目录描述，
需要时才经工具读正文。共享笔记由作者保存，模型草稿只留在提出它的会话。
两项机制默认关闭，独立配置。见 [v0.5 使用说明](docs/demo-v0.5.md)
和 [本地模型对照](docs/research/v05-project-context.md)。

文献子任务支持显式 `/literature`。三道合成题全部触发，两个回答带有效引用。场景 A 用 IL23R／IBD 跑通公开检索、语义审查、引用回溯与证据型导出。场景 B 用 GSE96583 的真实计数跑通 QC、探索性聚类、配对供者差异与研究包重跑。两个场景的研究包都带自动 Methods 草稿。场景 B 已换两组 QC 选择再跑。见 [本轮验收记录](docs/research/v05-scenarios.md)。

工具来源可通过独立开关成为带哈希的 kernel 输入。四道靶点扩展题已实跑，本地文本模型的自主检索覆盖未达标。实际 QC 图通过 Apple Vision 识读标签。通用视觉语言模型与真实外部端点待测。见 [v0.5 发布验收](docs/release/v0.5-acceptance.md)。

**v0.6 已生成开发包 `0.6.0.dev0`。** 数据分级和审计页经过浏览器检查，macOS 内核和离线 stdio MCP 通过真实进程测试，HTTPS 白名单代理已实现。Docker 定义和部署说明已补齐。需在有 Python 容器基础镜像、Linux 系统依赖和可解析公开地址的环境完成部署烟测。见 [v0.6 验收](docs/release/v0.6-acceptance.md)。

**v0.4 仍是候选版。** 本机已经用真实 Jupyter、Chromium 和解包脚本验证重跑及研究包，
候选 wheel 与样例研究包保留。暂缓的三项验收单独记录：
**Linux 端到端独立重复、第二台机器重跑研究包、公开基准实跑**。
完成条件见 [v0.4 验收清单](docs/release/v0.4-acceptance.md)。

## 接下来

- **作者**：科学验收 v0.5 四道靶点题的回答（`evals/results/v05/target-expansion-remote/*/rendered.md`，只在服务器本地），以及公开样例和发布。
- v0.4：把研究包拿到另一台物理机器上重跑（例如 Mac 导出的包到这台服务器，或反过来），补上最后一项。
- v0.5：靶点题的漏项（TYK2 的 JH2 选择性、PCSK9 的结局试验、NOD2 的三个主要变体）是检索路由问题还是合成问题，先看原始记录再决定，不为单题写规则。
- v0.6：本机模型（Ollama）在服务器上的端到端演练，需要先装 Ollama。
- 观察到但没处理：沙箱 kernel 启动时仍往终端打印 ipykernel 的提示文字；思考模式的 DeepSeek reviewer 很慢，长回答的审查可能要几分钟。

**设计在 2026-11-17 重新定了方向**：作者把项目交给 AI 当 owner，作者已读过并认可 `docs/DESIGN.md`。决定记为 ADR-014 至 018，ARCHITECTURE / PRODUCT 升到 v0.4，ROADMAP 从 v0.2 起重排。
沙箱、下载工具和证据绑定都已合进 `main` 并 push（2026-11-18）。以后的 commit / push 仍然只在作者明确要求时做。

方向的要点（细节看 DESIGN.md）：
1. 结论在写出时绑定证据，数字从 run 输出里取，引用带逐字原话（ADR-014）。
2. 可信度五级：断言 → 有据 → 已审查 → 已复现 → 已独立重复（ADR-015）。
3. Web 工作台提前到 v0.3，以研究记录为中心（ADR-016，取代 012）。
4. kernel 用 bubblewrap 隔离，网络默认关闭（ADR-017）。原先留给作者选的方案已由 owner 选定为方案 1。
5. harness 的机制可单独开关，用评测提升说话（ADR-018）。

## v0.2 Grounded 的已完成记录

### 1. kernel 隔离（ADR-017）✅ 2026-11-18
- [x] `runtime/sandbox.py`：bwrap 参数、可用性探测、分级决定；`JupyterKernel(sandbox=...)`；`Kernel.isolation` 记入 `run_started`。
- [x] internal / confidential 在隔离不可用时拒绝；public 带警告运行；`[kernel] network = true` 仅 public。
- [x] 测试：单元 12 个（参数、策略、workspace），集成 8 个（联网失败、项目外文件不可见、数据目录只读、`.bioquorum/` 不可见、配置只读、无密钥、打断和超时后 kernel 存活、pandas 读写）。
- [x] `SECURITY.md`；worker 系统提示说明沙箱。
- [x] **数据下载工具** `download_file`（2026-11-18，`tools/builtin/download.py`）：存到 `downloads/` 和 CAS，URL / hash / 大小进事件；只限 public 项目；拒绝私有和本机地址；流式大小上限。单元测试 22 个；实测从 NCBI GEO 下了 9.4 MB 的文件，沙箱 kernel 能读。
  - 局限：internal / confidential 项目现在取不了公开数据。等真有需要时再定（候选：按主机白名单放开，URL 本身算不算泄露要想清楚），需要新 ADR。
- [x] 用真实模型跑一次 `bq run`，确认模型看到"不能联网"后会改用工具（2026-11-18，见第 2 步的冒烟测试）。

### 2. 证据绑定（ADR-014）✅ 2026-11-18（代码和离线测试）
- [x] 设计笔记写进 ADR-014（语法、别名、格式化、结论何时算 `grounded`）。
- [x] `runtime/values.py`：kernel 启动 / 重启时注入 `bq`；`bq.value()` 发自定义 MIME；`tools/runs.py` 写进 `run_finished.values`（失败的 run 不记）。
- [x] `review/binding.py`：解析 `{{name}}`、`{{name:spec}}`、`[@s3 "原话"]`、`[@PMID:123 "原话"]`；渲染；`ground_claim()`。`Evidence` 加 `values`、`sources`；来源别名 `s1, s2…` 由事件顺序决定，agent 上下文里同一规则加 `[source sN]` 行。
- [x] 状态机加 `grounded`；**级别不能跳**：没绑定的结论通过审查仍是 `unverified`（v0.1 是 `reviewed`）。绑定失败 = `binding` error finding → `disputed`。
- [x] agent 循环退回失败的绑定，最多 2 轮；开关 `[agent] binding`、`[agent] binding_retries`。
- [x] CLI：回答里填入记录的值，失败的绑定标出来，下面列出每个绑定指向哪个 run / 工具调用。
- [x] 测试：单元 328 个（原 244），集成 16 个（含沙箱里的 `bq.value`）；审查基线不变（21/24，0 误报）。
- [x] **真实模型冒烟测试**（2026-11-18，GPT-6.1-sol 当 worker，DeepSeek 审查，项目 `~/bq-demo`，三道题，几美分）：
  - 二甲双胍文献题：模型自己用了 11 处原话绑定，全部逐字核对通过，退回 0 轮；18 条结论 5 条 `reviewed`，其余是没带原话的句子和文献条目，显示为"仅为断言"。
  - Pima 糖尿病数据题：模型用 `download_file` 取数据（没在 kernel 里联网，ADR-017 那一项也算验证了），用 `bq.value` 声明了 5 个量，回答里的数字全部是填进去的。修正后三条数值结论都是 `reviewed`。
  - TYK2 留出题（规则没见过）：引用全部核对通过，包括 Open Targets 的 JSON；暴露了带直引号的原话解析不了的问题。
  - 由此修了 4 处（见 CHANGELOG）。这些是冒烟测试，**不是遵从率评测**：题少，而且前两题参与了修规则，算"看过的"。
  - 观察到但没处理：模型爱把原话堆在段尾，抽结论时数字和原话被拆开（提示词已加一句，效果待评测）；kernel 环境里没有 scipy，模型白跑了两次 run（等 v0.2 的 pixi 环境，或在提示词里说明可用的包）；沙箱 kernel 启动时往终端打印一段 ipykernel 的 "NOTE: When using the `ipython kernel` entry point…"，应改为收进日志。
- 已知局限：原话的来源只能是本会话的工具结果，kernel 里读的本地文件（例如用户给的 PDF 转出的文本）不能当原话来源；需要时加一个读文件的工具路径，而不是放宽规则。`bq.value` 只收标量。投影表里还没有命名值（v0.3 界面要用时再加，届时先接 Alembic）。

### 3. 评测（提前到预算之前）
ADR-018 要求用配对结果决定默认值。初测后保留绑定提示，自动退回默认设为 0，保留显式开启。
- [x] `evals/binding_eval.py` 对比关绑定、只开绑定提示、同时开绑定提示和退回。在冻结的引用题、计算题上报告有据占比、rubric、费用、耗时和退回轮数，并从模型写出的留出结论重放数字错误注入。
- [x] DeepSeek V4 Pro、Qwen3 4B Instruct、Llama 3.2 3B 共 54 次真实运行和数字注入见 [绑定评测](docs/research/binding-eval.md)。Linux OrbStack 环境的 16 项集成测试全部通过。
- [x] 单独测试绑定失败反馈。V4 Pro 和 Flash 在留出集一轮分别修复 8/8 和 7/8，按人工核对计。原本有据的邻近结论也可能被撤回。本轮没有第二轮事件。暂保持退回默认 0，保留显式开启。详见 [修复对照](docs/research/binding-repair-eval.md)。
- [x] 完整 harness 与最短提示加 kernel 的真实研究数据对照。两套模型共 30 个组合，留出题新增有据结论，未观察到一致的准确率增益。退回在 10 个启用组合中触发 1 次，增加 4 次 worker 调用，默认继续关闭。DeepSeek Chat 的推理字段往返缺口已修复并通过回归。详见 [真实研究数据对照](docs/research/harness-research-eval.md)。

### 4. 循环按预算运行（ADR-018、019）✅
- [x] 独立配置 token、估算美元和时间预算。达到阈值即停止启动新工具，保留一次无工具收尾；审查独立计量。
- [x] 压缩只替换已结束的上下文前缀，证据仍从原始事件取得；CLI 流式模式显示即时生成进度，最终绑定完成后呈现研究正文。
- [x] TOML 可配置模型费率。CLI 区分估算费用、显式零价格和未知价格。
- [x] 本地 Qwen 的 12 个配对组合测完，按开发题与留出题分开报告。预算触发一次并停住后续工具，压缩增加十次摘要调用，流式进度都在完成前收到增量。三个开关均按需开启。 [运行控制对照](docs/research/v02-runtime-controls.md)

### 5. 场景与小债 ✅
- [x] B 使用真实 PBMC 3k，在 bubblewrap 内由 Python 计算，R Matrix 独立复算。过滤后为 2,638 个细胞和 13,656 个基因，数值和散点图回溯到输入哈希和运行。
- [x] C 使用真实 PubMed 摘要完成二甲双胍证据表，五条引用逐字绑定并通过公开标识符在线核验。演示用预定义模型回复，科学结论待作者判断。
- [x] MCP 传输断开后在下一次请求重连。Alembic 自动升级旧库并保留事件。在线文献标识符核验经工具权限和审计执行。
- [x] 验收产物在本地 `evals/results/v02-acceptance/`，开发与本地模型留出审查回归见 [评测记录](docs/research/v02-runtime-controls.md)。

## 需要作者做的事

v0.11.8 科学验收已通过；v0.11 的提交与推送由作者决定。

0.10.8 的两组正式记录均已核对归档。

此前版本的记录如下。

1. ~~读 `docs/DESIGN.md`~~ 已读，已认可（2026-11-18）。
2. ~~commit / push~~ 已完成（2026-11-18）。
2a. ~~跑一次真实的 `bq run`~~ AI 已用作者的 key 跑了三道题（2026-11-18）。
2b. ~~commit 证据绑定的改动~~ 已完成（2026-11-18）。
3. v0.1 遗留的一项验收（可选，5 分钟）：在 Claude Code 里 `claude mcp add bioquorum -- …/bq mcp serve -C ~/bq-demo`，步骤在 `docs/demo-v0.1.md` 第 4 步。终端录屏那一项取消了。
4. API key 只在自己的终端里 export；Claude Code 要从那个终端启动才能读到。加依赖时自己运行安装命令。
5. 公开发布前确认 PyPI 名 `bioquorum` 和商标。
6. v0.2 新增 Alembic，依赖已写入锁文件。由作者运行 `uv sync --locked`，常规 `uv run` 也会同步环境。请在提交前读 B 或 C 的一份回答，完成科学验收。

## 怎么验证一切正常（接手第一件事）
```bash
uv sync --all-groups
uv run pytest && uv run lint-imports && uv run ruff check . && uv run pyright   # 单元测试，9 条分层契约
uv run pytest -m integration                                                    # 真实 Jupyter kernel，含沙箱（16 个）
uv run pytest -m live          # 需要 OPENAI_API_KEY / DEEPSEEK_API_KEY 和 biomcp（4 个，几美分）
uv run python evals/review_eval.py                                              # 审查检查：21/24，0 误报
```

## 回来后对 AI 说的话
> 继续 BioQuorum。先读 AGENTS.md 和 NEXT.md，再读 docs/DESIGN.md、ROADMAP.md、docs/ARCHITECTURE.md 和相关 ADR。从 NEXT.md 写的那一步（例如 0.7.0）开始，按 ROADMAP 第 0 节的完成标准做完一步再做下一步，做完更新 ROADMAP 的勾选和 NEXT.md。

## 文档地图
| 文件 | 内容 |
|---|---|
| `AGENTS.md`（`CLAUDE.md` 引用它） | AI 协作约定、环境约束、踩过的坑、评测纪律 |
| `docs/DESIGN.md` | 设计理念：为什么这样做（四份文档冲突时它优先） |
| `docs/ARCHITECTURE.md` v0.4 | 最高技术约束（承重 / 可调） |
| [架构决策 001–032](docs/adr/) | 011 由 013 取代，012 由 016 取代。工具来源进入计算内核见 [025](docs/adr/025-research-record-handoffs.md)，私有部署边界见 [026](docs/adr/026-private-runtime.md)，审查与重放的一致性见 [027](docs/adr/027-review-and-replay-integrity.md)。 |
| [v0.6 部署验收](docs/release/v0.6-acceptance.md) | 对照 ARCHITECTURE §8 阅读，可查各项的本机实测结果及部署环境待验收项。 |
| `ROADMAP.md` / `docs/PRODUCT.md` v0.5 | v0.7 到 v1.0 的逐步任务 / 产品定义 |
| `CHANGELOG.md` | 版本变更 |
| `docs/research/reviewer-experiment.md` | 跨家族审查假设的对照实验（结论：不成立） |
| `docs/research/review-checks.md` | 确定性审查检查的规则与实测 |
| `docs/demo-v0.1.md` / `docs/demo-v0.3.md` | CLI 和工作台演示与验收步骤 |
| `docs/archive/` | 文档旧版本 |

## 2026-11-20 README 文案更正

已按作者原意更正 README 开头对其抗体药物研发参与经历的中英文表述。
