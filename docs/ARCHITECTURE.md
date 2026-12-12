# BioQuorum 架构设计

> 状态（2026-12-10）：本文随代码持续修订，不再单独编版本号。对应代码 `1.0.0rc1`（以 `pyproject.toml` 为准），承重决定记录至 ADR-068。标"（v1.6 设计）"的内容尚未实现：§6.10、§6.11 的领域检查、关口与上下文装配。候选台账（ADR-067）已在 1.6.1 实现，实测数据录入和实测阶梯（ADR-066）已在 1.6.2 实现。旧版存档：[v0.3](archive/ARCHITECTURE-v0.3-2026-11-17.md)、[v0.2](archive/ARCHITECTURE-v0.2-2026-11-13.md)、[v0.1](archive/ARCHITECTURE-v0.1-2026-11-11.md)。
>
> 2026-12-07 的改动：原则 10 与 §6.1、§6.7、§8 按 ADR-065 改为"高分级项目使用远端模型须有负责人的明示同意"（1.6.0 已实现）；原则 5、16 与 §6.10、§6.11 按 ADR-068 写明两类写入；§6.11 的候选分子改为候选、构建体、批次三层（ADR-067），性质测量写明实测阶梯与三条录入路径（ADR-066）；§2、§3 补上 `application/`、`sdk/`、`web/`，新增 §6.12；§2 的规则与 import-linter 的 10 条契约逐条对齐；§6.1、§6.7 的密钥引用按代码改为只支持 `env:NAME`；§6.6 主循环按 ADR-028 改为计划审批可选；§5.7、§8、§3 等处与代码不符的陈述一并更正。
>
> 以下两段是 v0.4（2026-11-17）与 v0.3 的历史改动说明，保留备查。
>
> v0.4 相对 v0.3 的改动（理由见 [DESIGN.md](DESIGN.md)）：v0.1 的承重决定全部保留；新增 ADR-014 至 018。§1 增加原则 12 至 14；§5.7 状态机扩展为五级（ADR-015）；§6.5 增加证据绑定（ADR-014）；§6.6 写明 agent 层的机制与开关（ADR-018）；新增 §6.9 `server/` 与 `web/`（ADR-016 取代 ADR-012）；§8 kernel 隔离方案定为 bubblewrap（ADR-017）。**标"v0.x 起"的内容尚未实现，以代码为准；§5.3 的事件表只列已注册的类型，新类型随实现加入。**
>
> v0.3 相对 v0.2 的改动（全部是实现中补充的细节，没有改动承重决定，唯一的决定变更走了 ADR-013）：
> §6.1 模型层实现要点（底层 `Model.request()`、调用 ID、thinking 按家族回放、Responses API、provider 默认分级、配置合并）与 reviewer 选择规则（ADR-013 取代 ADR-011）；§6.2 `Kernel` 接口加 `ExecutionEnd` 终止帧和 `shutdown()`；§6.4 `classification_floor` 的确切含义、`target(args, ctx)`、`invoke()` 不抛异常且每个调用都有结果事件、外部 MCP 包装与分层、录制回放；§6.5 证据结构与审查流程；§6.6 agent 循环与入口；§6.8 models 的 cassette 键；§8 kernel 可直接联网的实测风险；§3 用户项目目录布局。import-linter 契约从 6 条增至 8 条（ADR-006 的 agent 限制、mcp SDK 只在 mcp/）。
> 设计理念见 [DESIGN.md](DESIGN.md)，产品定义见 [PRODUCT.md](PRODUCT.md)，调研见 [research/landscape-2026-11.md](research/landscape-2026-11.md)，路线图见 [../ROADMAP.md](../ROADMAP.md)。
>
> 本文是项目的最高约束。代码和文档冲突时，先改文档再改代码；改动承重决定必须新增一条 ADR（见 §11）。
> 2026-12-07 新增 §6.10，规定项目全生命周期上下文与 CRO 交接的目标架构。现有研究线背景读取见 §6.6。
> 2026-12-07 新增 §6.11 与原则 16：产品收窄到抗体发现至 PCC，候选分子成为项目下的一等记录（ADR-064）。§6.10 的项目管理记录改为挂在候选分子和关口之下。

---

## 0. 怎么读这份文档

架构里的决定分两类，文中用标记区分：

- **【承重】**：改动代价极高，必须从第一个 commit 起遵守，由工具（import-linter、pytest、pre-commit）强制。改动需要新增 ADR。
- **【可调】**：现阶段的合理选择，实现中发现更好的方案可以直接改，改完更新本文即可。

没有标记的段落是说明性内容。§10 "未来方向"不构成任何约束。

---

## 1. 设计原则

1. 【承重】**科学层和 agent 层分离。** 科学层（runtime、provenance、connectors、skills、mcp、tools）不依赖 agent 层，可以单独作为 MCP Server 运行。换掉 agent 内核，科学层的投入不丢。
2. 【承重】**事件日志是唯一写入路径。** 会话中发生的每件事都先写成只追加的事件；Run、Artifact、Claim、ModelCall 等表全部是事件的投影，可以删掉重建。UI 推送、审计、溯源、重放、模型上下文，都从同一份事件派生。
3. 【承重】**自有的规范消息格式。** 事件日志里存的是 BioQuorum 自己定义的消息和工具调用模式，provider 的原始内容只作为不透明附件保存。Pydantic AI 的类型只出现在 `models/` 内部。
4. 【承重】**一份工具定义，两个出口。** 每个工具只在 `tools/` 注册一次，agent 工具列表和 MCP Server 的工具列表都从同一个注册表生成。
5. 【承重】**工具层是唯一的执行咽喉。** 模型发起的任何写入，以及事件日志之外的一切副作用（执行、联网、文件、外部服务），都经 `tools.invoke()`：权限检查、数据分级检查、审计记录、工具事件写入都发生在这一处，agent 层不能绕过。人发起的控制事件（提问、设置、决定、归档、同意、对模型提议的确认）由 `application/` 直接追加，actor 为 `user` 或 `system`（ADR-068，§6.12）。
6. 【承重】**工具返回的内容是不可信输入。** 网页、文献摘要、数据库返回、文件内容，进入模型上下文前都标记为 untrusted，并与系统指令明确隔离。
7. 【承重】**大数据留在 kernel。** 模型只看摘要（形状、表头、统计量、缩略图），不看原始数据。
8. 【承重】**后端只用 Python。** 前端是唯一例外（`web/`，ADR-029，见 §6.9）。
9. 【可调】**依赖少而稳。** 每引入一个依赖都写明理由，核心依赖锁定版本。
10. 【承重】**默认安全。** 零遥测；敏感操作需要授权；密钥永远不进入模型上下文；未经负责人明示同意的违规调用直接拒绝并记审计，不静默降级。同意只适用于模型路由，按"项目 × provider"给出，只有人能给（ADR-065）。工具、沙箱和跨组织传输的分级规则没有同意这条路。
11. 【承重】**可测试优先。** 每一层都要能在不联网、不调模型、不启动真实 kernel 的情况下测试（见 §6.8）。做不到的设计不接受。
12. 【承重】**结论在写出时绑定证据**（v0.2 起，ADR-014）。读者看到的数字来自证据库，不来自模型输出的字符；引用附带能在来源里逐字找到的原话。没绑定的内容显示为"仅为断言"。
13. 【承重】**界面不持有不能从事件推出的状态**（v0.3 起，ADR-016）。CLI、MCP Server、Web、SDK 各入口走同一套 `application/` 调用（§6.12）。
14. 【承重】**harness 的机制可单独开关，用评测上的提升说话**（ADR-018）。
15. 【承重】**项目上下文可按当时的记录重建，披露范围随任务确定。** 项目管理记录涉及科学依据时引用其固定版本。一次模型读取和一次对外传输各有自己的范围和依据。见 §6.10、ADR-063。
16. 【承重】**候选分子的状态只从事件推出，性质值只从证据取得。** 模型可以提议性质值，不能写入。写入只有两条路：工具经 `tools.invoke()` 从已登记材料确定性提取，或负责人确认模型的提议（人发起的控制事件，由 `application/` 追加，ADR-068）。负责人的确认只确定归属，不提升等级。实测值用单独的实测阶梯，不与 §5.7 混用（ADR-066）；候选分子的身份是 ID，不是序列（ADR-067）。关口判定不改变 §5.7 的可信度等级。见 §6.11、ADR-064（v1.6 设计）。

---

## 2. 分层架构

```
┌──────────── 入口层 ───────────────────────────────────────────────────┐
│ cli/  bq 命令、MCP Server 模式的组装                                  │
│ server/  FastAPI · SSE（承载 web/ 工作台）     sdk/  Python 脚本接口   │
├──────────── 应用层 ───────────────────────────────────────────────────┤
│ application/  各入口共用的组装与控制：轮次 · 设置 · 读视图 · 验证编排   │
├──────────── agent 层 ─────────────────────────────────────────────────┤
│ agent/   编排：主循环 · 预算 · 压缩 · 子任务                           │
│ review/  审查：claim 抽取 · 绑定 · 检查器                              │
│ models/  模型：provider 配置 · 路由与回退 · 消息转换 · cassette        │
╞═══════════════════════════════════ 科学层（可独立运行）═══════════════╡
│ tools/      工具注册表 + invoke() 咽喉                                │
│ runtime/    kernel 管理 · 输出摘要 · 沙箱 · 计算作业工作端             │
│ provenance/ 内容寻址存储 · 血缘 · 研究包                              │
│ connectors/ 数据库连接器   skills/ SKILL.md 加载   mcp/ 客户端+服务端  │
├───────────────────────────────────────────────────────────────────────┤
│ policy/  权限 · 分级 · 出站 · 密钥        storage/  事件存储 · 投影    │
│ core/    领域模型 + 规范消息格式（纯 Pydantic，无外部依赖）            │
└───────────────────────────────────────────────────────────────────────┘
```

`web/`（仓库根）是前端源码，不是 Python 包；构建产物放在 `server/web/` 随包发布（ADR-029）。

【承重】**依赖方向**，由 import-linter 在 pre-commit 和 CI 中检查。上层可以 import 下层，反过来不行；同一行用 `|` 隔开的包互不 import：

```
cli
sdk | server
application
agent
review
models
tools
runtime | provenance | connectors | skills | mcp
policy | storage
core
```

规则（与 `pyproject.toml` 的 10 条契约一一对应）：
1. 上面的分层顺序（layers 契约）。
2. `sdk` 只 import `application` 与 `core`，不直接 import 其余任何包（ADR-061）。
3. 科学层及以下（`tools`、`runtime`、`provenance`、`connectors`、`skills`、`mcp`、`policy`、`storage`、`core`）禁止 import `agent`、`review`、`models`、`application`、`server`、`cli`、`sdk`。
4. `core` 不 import Pydantic AI、SQLAlchemy、FastAPI、jupyter_client、provider SDK、pandas、anndata、numpy、typer、rich；按分层它也不 import 项目内其他包。
5. `models` 是唯一允许 import `pydantic_ai` 和 provider SDK（`openai`、`anthropic`）的包。
6. `storage` 是唯一允许 import `sqlalchemy` 和 `alembic` 的包（ADR-020）。
7. `runtime` 是唯一允许 import `jupyter_client` 的包（ADR-009）。
8. `agent`、`review`、`models` 不直接 import `runtime`、`connectors`、`mcp`，只经 `tools` 间接到达（ADR-006）。
9. `mcp` 是唯一允许 import MCP SDK 的包。
10. `server` 是唯一允许 import FastAPI、Starlette、Uvicorn 的包（ADR-021）。

`application` 可以 import 它以下的各层来完成组装，但受第 5、6、7、9、10 条约束；它的职责与写入边界见 §6.12（ADR-068）。

---

## 3. 目录结构

只列每个包里有代表性的模块，完整清单以代码为准。

```
bioquorum/
├── pyproject.toml            # uv；一个 Python 包；import-linter 契约写在这里
│   （用户的项目目录：bioquorum.toml 配置 + .bioquorum/{project.json, bioquorum.db, cas/}，数据跟着项目走）
├── uv.lock
├── AGENTS.md                 # 给所有 AI 协作者的约束，指向本文和 docs/adr/
├── CLAUDE.md                 # 用 @AGENTS.md 引用上一份，加 Claude Code 专用补充
├── src/bioquorum/
│   ├── core/                 # ids.py, events.py, messages.py, entities.py, enums.py, hashing.py, status.py, refs.py …
│   ├── storage/              # events.py, db.py, rebuild.py, migrations/（Alembic）, projections/（唯一写投影的地方）
│   ├── policy/               # permissions.py, classification.py, egress.py, secrets.py
│   ├── runtime/              # kernel.py（接口）, jupyter.py, fake.py, manager.py, sandbox.py, summarize.py, values.py, compute_worker.py
│   ├── provenance/           # cas.py, serializers.py, manifest.py, methods.py, catalog.py, recompute.py
│   ├── connectors/           # institution.py, records.py, pages.py
│   ├── skills/               # loader.py, package.py, specialists.py, builtin/
│   ├── mcp/                  # client.py, server.py, replay.py
│   ├── tools/                # registry.py, invoke.py, spec.py, runs.py, external.py, exits.py, builtin/ …
│   ├── models/               # config.py, routing.py, registry.py, client.py, convert.py, cassette.py
│   ├── review/               # claims.py, binding.py, evidence.py, service.py, checks/
│   ├── agent/                # loop.py, context.py, budget.py, compaction.py, prompts.py, subtasks.py, literature.py
│   ├── application/          # 入口共用的组装与控制（§6.12，ADR-068）：controls.py, research.py, workspace.py, settings.py, verify.py …
│   ├── server/               # app.py（FastAPI，ADR-016）；web/ 是前端构建产物，随包发布
│   ├── sdk/                  # 研究脚本用的公开接口（ADR-061）
│   └── cli/                  # main.py（typer）, runner.py, compute.py
├── web/                      # 工作台前端源码：React + TypeScript + Vite（ADR-029）
├── bundle-spec/              # 研究包规范 + JSON Schema（manifest v0、v1）
├── evals/                    # 评测脚本与语料；injected-errors/ 注入错误语料
├── tests/                    # unit/ integration/ live/ e2e/；cassettes/ 录制的模型响应；fixtures/
├── examples/                 # 各版本的离线示例与对照结果
├── scripts/                  # 文档站构建、发行检查、冒烟脚本
├── docs/                     # 本文、DESIGN、PRODUCT、adr/、research/、archive/
└── .github/workflows/        # ci.yml, docs.yml, release.yml
```

【可调】包的边界比文件数重要。一个包一开始可以只有 `__init__.py` 和一个模块，不要为了填满目录树写空代码。

---

## 4. 技术栈

| 用途 | 选型 | 标记 | 备注 |
|---|---|---|---|
| 语言 / 包管理 | Python 3.12+ / uv | 承重 | |
| 领域模型 | Pydantic v2 | 承重 | `core/` 只依赖它 |
| Agent 内核 | Pydantic AI v2 | 可调 | 只在 `models/` 出现；跨 provider thinking、FallbackModel、MCP 客户端现成 |
| 模型网关 | 不内置 LiteLLM | 承重 | 网关由用户作为 OpenAI 兼容端点配置（ADR-004） |
| 存储 | SQLite（WAL）+ SQLAlchemy 2 + Alembic | 可调 | 事件表 + 投影表；团队版可换 Postgres |
| 执行 | jupyter_client + ipykernel / IRkernel | 可调 | 标准协议，可导出 ipynb；接口抽象见 §6.2 |
| 环境 | pixi 或 uv | 可调 | 每个项目一个环境；锁或版本清单的 hash 进 Run（ADR-054、055） |
| MCP | 官方 `mcp` Python SDK | 承重 | 客户端和服务端都用 |
| ID | ULID 字符串 | 承重 | 可排序，见 §5.1 |
| 哈希 | SHA-256 | 承重 | 见 §5.6 |
| CLI | typer + rich | 可调 | |
| Web | FastAPI + SSE；前端 React + TypeScript + Vite（§6.9，ADR-029） | 可调 | 构建产物随包发布，用户不需要 Node |
| 测试 | pytest、自录 cassette、`httpx2.MockTransport`、FakeKernel | 承重 | 见 §6.8 |
| 质量 | ruff、pyright、import-linter、pre-commit | 承重 | |
| 评测 | `evals/` 下的自有脚本 | 可调 | 没有采用 Inspect AI |
| 文档 | `scripts/build_docs.py`（markdown-it，离线构建静态站） | 可调 | 没有采用 mkdocs |

---

## 5. 核心数据模型 【承重】

`core/` 是本文第 5 节的代码化。以代码为准，本节描述意图和规则。

### 5.1 ID 与时间

- 所有实体 ID 是 ULID 字符串（26 字符，时间有序）。
- 时间戳为 UTC、RFC 3339、毫秒精度。
- 事件在会话内有连续递增的 `seq`，由 storage 分配，用于排序和分叉。

### 5.2 事件信封

```python
Event(
    id: ULID,
    session_id: ULID,
    seq: int,                       # 会话内递增
    ts: datetime,
    type: str,                      # 见 5.3
    schema_version: int,            # 该事件类型的 payload 版本，从 1 开始
    actor: "user" | "agent" | "reviewer" | "system" | "tool",
    causation_id: ULID | None,      # 触发本事件的事件
    payload: <该类型的 Pydantic 模型>,
)
```

规则：
- 事件只追加，不修改、不删除。纠错用新事件。
- 每种事件类型是一个 Pydantic 模型，注册在 `core/events.py`；`schema_version` 升级时保留旧模型并提供升级函数。
- 流式输出的 token 增量不是事件。它们通过 SSE 的瞬时帧推送，完整消息完成后才写 `assistant_message` 事件。

### 5.3 事件类型（v0.1 起）

| 类别 | 类型 |
|---|---|
| 项目 | `project_created`（v2 记录创建时的推荐开关，v1 项目沿用原设置） |
| 项目设置与连接器检查 | `project_settings_changed`, `connector_checked` |
| 候选登记、别名、状态与身份校订 | `candidate_registered`、`candidate_alias_added`、`candidate_status_changed`、`candidates_merged`、`candidate_split` |
| 构建体与制备批次 | `construct_registered`、`batch_registered` |
| 实测模板、导入与批量归属 | `measured_mapping_confirmed`、`measured_report_imported`、`measured_attribution_reviewed` |
| 实测重算与独立测定核对 | `measured_recalculation_linked`、`measured_agreement_checked` |
| 候选性质提议、确认记录与归属修订 | `candidate_measurement_proposed`、`candidate_measurement_recorded`、`candidate_measurement_attributed` |
| 远端模型披露 | `model_disclosure_consented`、`model_disclosure_revoked` 记录负责人的决定，`model_disclosure_invalidated` 记录打开项目时发现的端点主机变更 |
| 更正与复核 | `claim_review_flagged`, `claim_review_cleared`, `recompute_started`, `recompute_finished` |
| 研究决定与导出 | `decision_recorded`, `decision_revised`, `program_bundle_exported` |
| 外部计算作业 | `compute_job_planned`, `compute_job_updated`, `compute_job_attached` |
| 竞争假设与修订 | `hypothesis_ranking_recorded` |
| 研究线 | `program_created`, `program_updated`, `session_attached` |
| 机构材料修订 | `institutional_revision_imported` |
| 材料版本 | `material_registered`, `material_superseded`, `material_withdrawn` |
| 项目笔记 | `project_note_saved`, `project_note_drafted` |
| 会话 | `session_created`, `session_forked`, `session_title_set`, `session_archived`, `session_unarchived` |
| 对话 | `user_message`, `assistant_message` |
| 模型 | `model_call_started`, `model_call_finished`, `model_call_failed`, `model_evaluated`, `model_route_fallback` |
| 工具 | `tool_call_requested`, `tool_call_finished`, `tool_call_failed` |
| 计划 | `plan_drafted`, `plan_proposed`, `plan_approved`, `plan_step_done`, `plan_abandoned`, `plan_deviation` |
| 权限 | `permission_requested`, `permission_decided`, `session_permissions_reset` |
| 执行 | `run_started`, `run_output`, `lineage_observed`, `run_finished`, `run_failed`, `run_cancelled`, `run_timed_out` |
| 产物 | `file_registered`, `artifact_version_created`, `artifact_status_changed` |
| 结论 | `claim_extracted`, `claim_status_changed` |
| 审查 | `review_started`, `review_finding`, `review_finished`, `finding_resolved` |
| 机构读取许可 | `institutional_read_authorized` |
| 方法比较 | `comparison_planned`, `comparison_arm_started`, `comparison_arm_finished` |
| 复现 | `rerun_started`, `rerun_finished`, `replication_started`, `replication_finished`, `bundle_exported` |
| 研究交互 | `turn_requested`, `turn_started`, `turn_resumed`, `turn_finished` |
| 文献子任务 | `literature_started`, `literature_finished`, `subtask_started`, `subtask_finished` |
| 首轮判断 | `first_pass_started`, `clarification_requested`, `clarification_answered` |
| 证据覆盖 | `coverage_planned`, `coverage_updated`, `coverage_closed` |
| 探索控制 | `context_compacted`, `exploration_stopped` |
| 系统 | `error` |

[ADR-069](adr/069-evidence-and-recovery-boundaries.md) 沿用上表事件名。以下六类事件升级到 v2，历史信封和内容原样保留。

- `run_finished` 可附工具从冻结 CSV 独立得到的列统计记录，旧版缺省为空。`turn_finished` 的失败原因单独存为错误码，旧版根据已有审计记录解释。
- `measured_attribution_reviewed` 只改性质时保留原始身份。`material_superseded`、`material_withdrawn`、`institutional_revision_imported` 在影响依赖时也使纯手工测量的台账版本失效。四类事件回放按原信封版本选择相应语义。

### 5.4 规范消息格式

模型上下文和事件日志共用这一套类型，定义在 `core/messages.py`：

```python
Message(role: "system" | "user" | "assistant" | "tool", parts: list[Part])

Part =
  | TextPart(text)
  | ThinkingPart(provider: str, opaque: bytes | None, text: str | None)   # 跨 provider 只保留 text 或丢弃
  | ToolCallPart(call_id: str, name: str, args: dict)
  | ToolResultPart(call_id: str, content: list[TextPart | ImageRefPart | DataRefPart],
                   trust: "trusted" | "untrusted", is_error: bool)
  | ImageRefPart(ref: DataRef, mime: str, thumbnail_ref: DataRef | None)
  | DataRefPart(ref: DataRef, summary: str)
```

- `ToolCallPart.call_id` 是 BioQuorum 分配的 ULID；到各 provider 的 ID 映射在 `models/convert.py` 内部维护，不进入事件。
- `assistant_message` 和 `model_call_finished` 事件可携带 `provider_raw: bytes`，只用于调试和审计，任何逻辑都不得依赖它。
- 发给模型的上下文 = 事件投影出的 Message 列表 + `context_compacted` 事件里的摘要。不存在第二份"对话历史"。

### 5.5 实体（均为事件的投影）

```python
Project(id, name, root_dir, data_dirs[], classification: public|internal|confidential,
        model_policy, env_id, created_at)

Session(id, project_id, title, parent_session_id?, forked_at_seq?, status)

Run(id, session_id, kernel_id, language, code, code_hash, env_lock_kind, env_lock_hash,
    inputs: [DataRef], outputs: [DataRef], stdout_ref, run_key,
    status: running|succeeded|failed|cancelled|timed_out, started_at, ended_at)

DataRef(uri, content_hash, size, kind: file|dataframe|anndata|figure|other)

Artifact(id, project_id, name, kind: figure|table|report|dataset|structure|notebook)
ArtifactVersion(id, artifact_id, version, parent_version_id?, content_hash,
                run_id, event_range: (seq_from, seq_to), description,
                status: VerificationStatus)

Claim(id, session_id, source_event_id, text,
      kind: numeric|citation|execution|causal|plan,
      refs: [RunRef | ArtifactRef | CitationRef],
      status: VerificationStatus)

ReviewFinding(id, session_id, claim_id?, artifact_version_id?, check: str,
              severity: info|warning|error, evidence: str,
              reviewer_model: str, status: open|addressed|dismissed)

ModelCall(id, event_id, provider, model, role, classification,
          input_tokens, output_tokens, cache_read_tokens, cache_write_tokens,
          cost_usd, cost_known, latency_ms)

AuditEntry(id, ts, actor, action, target, classification, detail)
```

所有投影表都可以用 `bq db rebuild` 从事件重建；重建结果必须与原表一致，这是 storage 层的核心测试。SQLite 表结构由 Alembic 管理，旧库在打开时升级（ADR-020）。

### 5.6 哈希与身份规则

- 算法统一为 SHA-256，十六进制小写。
- **文件**：对字节流哈希。
- **内存对象**：先序列化为规范形式再哈希。DataFrame 用 parquet（固定压缩参数、按列名排序），AnnData 用 h5ad，matplotlib 图用 PNG 加嵌入的源数据 hash；其他对象用 pickle 协议 5 并标记为"弱哈希"。
- **代码**：去掉行尾空白、统一换行后哈希，得到 `code_hash`。
- **环境**：每次运行保存所用 pixi 锁或 uv 版本清单的 SHA-256，并以 `env_lock_kind` 记录来源。uv 清单支持导出和本机核对。认证要求 pixi 锁、实际 kernel 环境指纹、隔离条件及结果均符合 ADR-022。旧事件的缺省类型按 ADR-055 处理。
- **Run 身份**：`run_key = sha256(code_hash + env_lock_hash + sorted(input content_hash))`。R 的哈希材料加上 `r\n` 前缀（ADR-039）。两次执行 `run_key` 相同而输出 hash 不同，就是复现失败；数值型输出允许按容差比较，容差记录在比较结果里。
- 内容寻址存储路径：`<store>/<hash[:2]>/<hash>`。

### 5.7 验证状态机

按 ADR-015 是五级加一个争议态，五级在代码里都已实现（`core/status.py`）。下图画前四级；`reproduced` 经独立重复一致（`replication_matched`）进入 `replicated`，不一致进入 `disputed`：

```
unverified ──绑定全部成立──▶ grounded ──review 通过──▶ reviewed ──rerun 一致──▶ reproduced
     │                         │                         │                         │
     └──── 绑定失败 / 任一检查 error / rerun 不一致 ──────┴─────────────────────────┴──▶ disputed
disputed ──绑定成立──▶ grounded（从底下重新往上走；review 通过只回到 unverified）
```

- 级别不能跳：每个通过类触发最多把状态抬一级，并且只从紧邻的下一级抬上来。没有绑定的结论通过审查后仍是 `unverified`（"仅为断言"）；重跑一致不替代有据和审查。`tests/unit/core/test_status.py` 检查这一点。
- `core/status.py` 的转移表始终保持每个（状态, 触发）都有定义。触发：`bindings_resolved`、`bindings_failed`、`review_passed`、`review_failed`、`rerun_matched`、`rerun_mismatched`、`replication_matched`、`replication_mismatched`。
- 不适用的级别如实显示为不适用。
- Claim 和 ArtifactVersion 共用这套状态。
- 这套状态只用于可重跑的计算与引用。外部实测值（CRO 报回的测定）另用实测阶梯，名称不同、界面不混用，见 §6.11（ADR-066，1.6.2 已实现）。本节的状态机不因此改动。
- 状态只能通过 `claim_status_changed` / `artifact_status_changed` 事件改变，事件里写明原因和触发的 finding 或 rerun。
- 一个回答的整体状态取其所有 Claim 的最低状态。

---

## 6. 关键模块设计

### 6.1 模型层 `models/`

配置（`~/.bioquorum/config.toml` 或项目内 `bioquorum.toml`）：
```toml
[providers.openai]
api_key = "env:OPENAI_API_KEY"          # 只写引用；缺省就是 env:<KIND>_API_KEY
[providers.local]
kind = "openai-compatible"
base_url = "http://localhost:8000/v1"   # 指向本机的端点默认允许全部分级
allowed_classifications = ["public", "internal", "confidential"]

[roles]
worker   = "openai:<model>"
reviewer = "local:<model>"              # 或 "auto"：按审查评测成绩选择，可与 worker 同家族（ADR-013）
# planner 和 summarizer 可选，缺省回退到 worker
```

- 【承重】角色集合为 `worker`、`reviewer`、`planner`、`summarizer`；v0.1 只要求前两个。`reviewer` 默认取审查评测成绩最好的模型，缺省回退到 worker；可选 `prefer_different_family = true`，成绩相近时优先不同家族（ADR-013，取代 ADR-011）。
- 【可调】模型属性写在配置的 `[models."provider:model"]` 下（审查评测成绩、上下文长度等），由 `config.py` 读取；没有单独的能力矩阵模块。
- 【承重】路由 `routing.py` 按项目分级和 provider 的 `allowed_classifications` 过滤候选，再按角色配置选用主模型或回退模型。没有可用路由时抛出 `PolicyViolation` 并写审计。
  - 按 ADR-065，高于远端默认级别的项目还须有负责人对该项目、provider、端点主机和分级的有效同意。工作台和 CLI 提供人发起的授权与撤销入口。SDK、子任务、其他模型角色及回退调用沿用同一检查。本机 loopback 端点按配置分级放行。每次使用授权的调用在 `model_call_started.disclosure_consent_id` 记录对应授权事件 ID。工具的 `classification_floor` 独立执行。
- 【承重】`convert.py` 是规范消息格式与 Pydantic AI 类型之间唯一的转换点。
- 【可调】tool call JSON 出错时修复或重试一次；重试仍失败则写 `model_call_failed`。
- 实现要点（v0.1）：
  - 只用 Pydantic AI 的底层 `Model.request()` 作 provider 适配器，不用它的 `Agent`：循环、事件、`invoke()` 都是我们自己的。依赖用 `pydantic-ai-slim[按需 provider]`，不装遥测组件。
  - 工具调用 ID：响应进来时给每个调用分配 ULID，后续轮次直接把 ULID 当 provider 的 tool_call_id 发回去（DeepSeek chat、OpenAI Responses 实测可行，前提是不回传服务端条目 ID），所以映射不需要持久化。
  - Thinking：按产生它的**家族**保存在 `ThinkingPart.provider`，`opaque` 存 provider 回放所需的元数据，只回放给同一家族，其余丢弃。DeepSeek 思考模式缺少上一轮 reasoning_content 时会直接拒绝请求。
  - OpenAI 新模型带工具必须走 Responses API（`api = "responses"`，openai 的默认值）；其他 OpenAI 兼容服务走 chat。
  - provider 默认分级：远端 provider 只允许 `public`、`internal`；`base_url` 指向本机的允许全部分级；可用 `allowed_classifications` 覆盖。密钥只写引用 `env:NAME`（缺省 `env:<KIND>_API_KEY`；`ollama` 和 ChatGPT 套餐为 `none`，后者走 OAuth 登录，ADR-048），配置里写明文密钥会被拒绝；解析后的值登记到 `policy/secrets` 以便打码。`keyring:` 前缀在配置里能通过格式检查，但解析时报"尚不支持"，目前不可用。
  - 配置来源：`~/.bioquorum/config.toml`（或 `$BQ_CONFIG`）与项目 `bioquorum.toml` 合并，项目覆盖全局。`bq models` 显示当前分级下每个角色的模型链。
  - `ModelClient.complete()` 写 `model_call_started/finished/failed`，沿回退链重试；它不写 `assistant_message`，那是调用方（agent / review）的事。

### 6.2 执行层 `runtime/`

【承重】接口：
```python
class Kernel(Protocol):
    kernel_id: str; language: str
    isolation: str                  # "bwrap" | "bwrap+net" | "seatbelt" | "none"（ADR-017、026），记入 run_started
    def execute(self, code: str, *, timeout: float | None) -> AsyncIterator[KernelOutput | ExecutionEnd]
    async def interrupt(self) -> None
    async def restart(self) -> None
    async def snapshot_variables(self) -> dict[str, DataRef]
    async def shutdown(self) -> None
```
`execute` 产出若干 `KernelOutput`，最后**恰好一个** `ExecutionEnd(status=ok|error|cancelled|timed_out)`；超时和中断也必须正常结束流。把一次执行记成 Run 事件（`run_started` … `run_finished`）的是 `tools/runs.py`，因为它同时需要 runtime、provenance 和 storage，而这三者是同层兄弟，互不 import。
两个实现：`JupyterKernel`（生产）和 `FakeKernel`（测试，按预设脚本返回输出）。除 `runtime/` 自身的集成测试外，所有测试用 `FakeKernel`。

- `KernelManager`：每个 Session 一个 Python kernel，按需 R kernel；跑在项目的 pixi 环境里；空闲超时回收，回收前可快照变量。
- 【承重】并发模型：单进程 asyncio；同一 Session 内的 Run 串行；不同 Session 并行。`interrupt()` 产生 `run_cancelled`，超时产生 `run_timed_out`，两者都正常结束 Run，不留悬挂状态。
- `summarize.py`：输出压缩成模型可看的摘要。DataFrame 给 shape、dtypes、head、describe；AnnData 给维度和 obs/var 列名；图存为产物并给缩略图。摘要的大小有上限，超出截断并注明。
- v0.9 的 R 内核使用项目 pixi 环境；两种语言通过声明的项目文件交接，由宿主保存内容哈希。R 使用同样的命名值 MIME。工作台跨轮复用内核，R 超时或中断后重新启动并使用新内核 ID（ADR-039）。
- 命名值（ADR-014）：`JupyterKernel` 在启动和重启后执行 `runtime/values.PRELUDE`，在 kernel 里定义 `bq`（不依赖 kernel 环境里装了 bioquorum）。`bq.value()` 发出 MIME 为 `application/vnd.bioquorum.value+json` 的 `display_data`，`tools/runs.py` 把它记进 `run_finished.values`；失败、超时、打断的 run 不记命名值。
- 【可调】血缘 hook：kernel 启动时注入，包装 pandas、anndata、numpy、matplotlib 的读写函数，把路径和 hash 记到当前 Run。hook 失效时 Run 仍然成功，只是 inputs/outputs 为空并打标记，不能因为 hook 让分析失败。

### 6.3 溯源层 `provenance/`

- `cas.py`：按 §5.6 的规则存取；写入时校验 hash。
- 研究包为每次运行记录所选环境的类型、摘要及可用清单路径。接收者可用匹配的 pixi 环境或已准备好的 Python 解释器复跑。缺失或混用的环境清楚列入复跑限制（ADR-055）。
- 【承重】**研究包 manifest 从 v0.1 起存在。** 最小字段：`spec_version`、`tool_version`、`created_at`、`project.classification`、`runs[]`（code、code_hash、env_lock_hash、inputs、outputs）、`artifacts[]`、`models_used[]`、`files{path: hash}`。字段只增不删，`bundle-spec/` 里的 JSON Schema 与代码同步。
- 研究包目录：
```
bundle/
├── manifest.json
├── README.md            # 校验、重跑与分享说明
├── Methods.md           # 从归档研究记录导出的 Methods 草稿
├── conversation.jsonl   # 事件日志，可选脱敏
├── runs/<id>/code.py
├── env/pixi.lock
├── data/manifest.json   # 输入数据来源 URI 和 hash；可选把数据打包
├── artifacts/
├── review/findings.json
└── rerun.sh             # 只需要 pixi，不需要 BioQuorum
```
- `rerun(artifact_version)`：重建环境，按 run_key 链重新执行，比较输出 hash，写 `rerun_finished` 并触发状态机。

### 6.4 工具层 `tools/`

【承重】工具定义：
```python
ToolSpec(
    name: str,
    description: str,
    input_schema: dict,                       # JSON Schema
    handler: Callable[..., Awaitable[ToolResult]],
    permission: "read_fs" | "write_fs" | "execute" | "network" | "connector" | "external_mcp",
    output_trust: "trusted" | "untrusted",   # 只有纯本地计算结果可以是 trusted
    classification_floor: "public" | "internal" | "confidential" | None,  # 该工具会把数据发到哪一级
)
```
- `classification_floor` 的含义：该工具的目的地**最多能接收哪一级项目的数据**。`None` 表示数据不出本机，任何项目都可用；`public` 表示只有 public 项目可用；以此类推。项目分级高于它即拒绝。
- `target(args, ctx)` 给出权限针对的对象（解析后的绝对路径、主机名等），必须与 handler 实际触碰的对象一致；文件工具先 `resolve()`（跟随符号链接）再做权限检查。
- `registry.py` 持有所有 ToolSpec。agent 的工具列表和 `mcp/server.py` 的工具列表都由它生成，不允许手写第二份。
- 【承重】`invoke(spec, args, ctx)` 是唯一执行入口，顺序固定：分级检查 → 权限检查（可能挂起等待用户决定）→ 写 `tool_call_requested` → 执行 → 写审计 → 包装为 `ToolResultPart(trust=spec.output_trust)` → 写 `tool_call_finished` 或 `tool_call_failed`。
  - 参数校验在分级检查之后、权限检查之前，失败写 `tool_call_failed`。
  - 审计由 `tool_call_finished` / `tool_call_failed` / `error(policy_violation)` 事件投影到 `audit_entries`，不另写。
  - `invoke` 对工具层面的问题（拒绝、参数错、handler 抛异常）不抛异常，一律返回 `is_error=True` 的 `ToolResultPart`；拒绝文本是 BioQuorum 自己生成的，标 `trusted`。错误文本写入事件前经 `policy/secrets.redact()`。
  - 输出可能来自远端（`network` / `connector` / `external_mcp`）的工具，`ToolSpec` 构造时禁止声明 `output_trust=trusted`。
- 内置工具（`tools/builtin/`）：`python_execute`、`r_execute`（ADR-039）、`read_file`、`list_files`、`download_file`、`citation_lookup`、`install_packages`（ADR-054）、`register_upload`；其余工具（研究线、材料、计划、笔记、比较等）在 `tools/` 下按用途分模块注册。`download_file` 是 kernel 断网后取外部数据的唯一途径（ADR-017）：`network` 权限，目标是主机名，`classification_floor = public`；拒绝私有和本机地址（每一跳重定向都查）；文件存进项目的 `downloads/` 和 CAS，URL 记在 `tool_call_requested`，hash 和大小以 `DataRefPart` 记在 `tool_call_finished`，不需要新事件类型。
- 外部 MCP 服务器的工具自动包装为 ToolSpec，`permission=external_mcp`，`output_trust=untrusted`。
  - 名字加命名空间 `<server>__<tool>`；`classification_floor` 取该服务器在配置里的 `clearance`，远端服务器缺省 `public`，只有标为 `local` 的才对所有分级可用；权限目标是 `mcp:<server>`。
  - 分层：`mcp/` 在 `tools/` 之下，不能 import 工具层。所以 `mcp/client.py` 和 `mcp/server.py` 只做协议转换，输入输出都是中立类型；包装成 ToolSpec 在 `tools/external.py`，MCP 出口接到 `invoke()` 在 `tools/exits.py`，组装在 `cli/`。`mcp` SDK 只允许在 `mcp/` 内 import（import-linter）。
  - MCP 出口返回的 untrusted 文本用 `core.messages.fence_untrusted()` 包裹，agent 出口用同一套分隔符；服务器的 `instructions` 说明分隔符的含义。
  - 录制与回放（`mcp/replay.py`）：`bq mcp record` 把真实服务器的工具列表和调用结果存为 cassette，配置里写 `replay = "<path>"` 就改用进程内回放，不联网。测试默认用回放，`live` 测试每晚检查上游是否漂移。
  - 传输断开时保留该次工具调用的失败记录，下次请求新建连接。SDK 连接由单独的任务持有和关闭。

### 6.5 审查层 `review/`

1. **抽取 Claim**：从 `assistant_message` 里抽出可检查的结论，写 `claim_extracted`。抽取用 reviewer 模型；抽不出 Claim 的回答整体保持 `unverified`。
2. **检查器**（`checks/`，每个实现 `Check` 接口，独立注册）：

| 检查 | 需要模型 | 说明 |
|---|---|---|
| `execution_evidence` | 否 | 声称算过的东西，事件里有没有成功的 Run |
| `value_match` | 否 | 结论里的数值与 Run 输出或源文件是否一致 |
| `citation_resolves` | 否 | 检查会话是否取得该引用；public 项目可开启 DOI / PMID 注册表核验 |
| `plan_complete` | 否 | 已批准计划的步骤是否都完成 |
| `citation_supports` | **是** | reviewer 模型读摘要，判断是否支持结论 |
| `method_sanity` | **是** | 常见统计错误，如未做多重检验校正、样本量过小 |

   - 检查只看 `review/evidence.py` 的中立结构（`Evidence`：runs、citations、plan、answer；`ClaimInput`：文本、类型、显式 run 引用），不碰 storage 和 models。`Evidence.from_events()` 从会话事件构造（引用来自文献类工具返回里的 PMID/DOI），`Evidence.from_case()` 从评测语料构造，所以同一套检查在两处行为一致。
   - 规则写成通用规则，不针对语料里的个案；实测与局限见 [research/review-checks.md](research/review-checks.md)。`tests/unit/review/test_corpus.py` 把语料上的结果固定为回归基线。
   - 审查流程（`review/service.py`）：`review_started` → 每条 `claim_extracted` → 每条 `review_finding` → 每条 `claim_status_changed` → `review_finished`。确定性检查的 finding 记 `reviewer_model = "deterministic"`。模型检查出错不影响确定性检查的结果，结束事件同时记录结论数和检查限制，旧事件按同一轮抽取记录读取。
   - 发给 reviewer 的来源摘要是工具输出，按 ADR-007 用 `fence_untrusted()` 包裹。
   - 公开标识符在线核验走 `citation_lookup` 的权限和审计路径。注册表不可用时，受影响的结论保持原有证据级别并列出待核验发现。
   前四个是确定性检查，不消耗模型调用，v0.1 先做。评测报告要分别报告两组的召回率和误报率，不能混在一起。v0.0 对照实验在确定性可核实的错误上没有发现同家族盲区（docs/research/reviewer-experiment.md）；判断类检查上的家族差异在 v0.2 补测。
3. **重跑**（可选）：关键 Run 在全新 kernel 里重新执行，走 §6.3 的 rerun。
4. **输出**：`review_finding` 写入事件流。主 agent 在下一轮必须对每条 `error` 级 finding 作出回应；【承重】同一条 finding 的往返次数上限为 2，超过则保持 `disputed` 并交给用户。
5. 独立重复（v0.4 起，ADR-015，取代原"共识模式"）：新会话、全新上下文，只给问题、输入和要计算的量的名字与定义，不给数值和代码；结果按容差比较，一致则进入 `replicated`。由用户触发，不默认执行。
6. **证据绑定**（已实现，ADR-014，`review/binding.py`；语法、别名、格式化见 ADR-014 的设计笔记）：
   - kernel 里 `bq.value(name, value, unit, desc)` 把命名值记入 Run（`run_finished.values`）；正文 `{{name}}` 在渲染时取值，读者看到的是记录的值。
   - 引用写成 `[@s3 "原话"]`（来源别名）或 `[@PMID:123 "原话"]`，原话必须是本会话某次非 kernel 工具返回文本的逐字子串（只归一化空白；JSON 结果也比较解码后的字符串）。来源别名按事件顺序给成功的非 kernel 工具结果编号（`review/evidence.source_aliases`），agent 上下文里同一规则生成 `[source sN]` 行，所以不需要存储。
   - `Evidence` 增加 `values`（命名值 → run）和 `sources`（可引用的工具结果）。
   - 解析是确定性的，在 `review/service.py` 里先于检查执行：至少一个绑定、全部成立、没有裸露的数字和文献 ID 的结论进入 `grounded`；绑定失败记 error 级 finding（检查名 `binding`），结论进入 `disputed`。`claim_extracted.refs` 记下 `ValueRef` / `QuoteRef`。检查看的是渲染后的文本（数值填入，原话写成 `"原话" [来源]`）；`value_match` 的证据也包括数据库类工具结果。
   - 没绑定的数字和引用不报错，显示为"仅为断言"，由上表的检查继续处理。外部回答（`--answer-file`）没有绑定，全部走上表的检查。
   - 解析失败的项由 agent 循环退回给模型（见 §6.6 的开关），往返上限同第 4 条。

### 6.6 编排层 `agent/`

- 主循环：用户消息 → 循环执行 tool call → 回答 → 触发审查。Agent 默认先做能独立完成的调查并给出判断，不等计划批准（ADR-028）。计划审批是可选项：`[agent] plan_default` 默认关闭，使用者也可以在单轮提问时附上计划，此时写 `plan_proposed`，批准后才开始执行。每一步都通过事件推进，循环本身无状态，崩溃后可从事件日志恢复。
- 【承重】agent 层不直接调用 runtime、connectors 或 mcp；一律经过 `tools.invoke()`。
- Compaction：上下文接近上限时用 summarizer 压缩早期历史，写 `context_compacted`。被压缩的只是模型看到的上下文，原始事件全部保留。
- Prompt 结构对缓存友好：系统提示、工具列表、skill 目录保持固定顺序；时间戳等易变内容放末尾。
- Prompt 中 untrusted 内容用固定分隔符包裹，系统提示明确说明分隔符内的指令不得执行。
- 实现要点（v0.1，`agent/loop.py`）：每一步都用 `agent/context.conversation()` 从事件重建上下文；工具调用一律 `invoke_by_name()`；没有工具调用的 assistant 消息即为回答；到达步数上限时不带工具再问一次，保证用户拿到回答。`invoke()` 保证每个调用 ID 都以 `tool_call_finished` / `tool_call_failed` 结束（拒绝也算），否则重建的历史里会有没有结果的工具调用，provider 会拒绝。
- 【承重】机制与开关（ADR-018）：下列机制各有独立配置开关，关掉后循环仍能跑；每个机制合入时附带 harness 提升评测的前后对比。主循环保持小，机制以可插拔步骤接入。
  - 预算（v0.2，ADR-019）：token、估算费用和用时阈值独立可配。已配置预算的运行省略显式步数上限时按预算推进。探索结束后可执行一次无工具回答，审查单独计量。
  - 压缩（v0.2）：`compact_at_bytes` 触发对话前缀摘要，保留最近问题与完整工具交互；证据仍取自完整事件。流式输出（v0.2）：`stream` 更新即时生成进度，解析绑定后的正文在完整回答写入后显示。
  - v0.8 的独立开关为 `[agent] coverage`、`first_pass` 和 `evidence_skills`。覆盖台账与讨论条目从本轮事件重建。对外查询走 `tools.invoke()`，公开来源的返回按不受信任材料处理。启用条件与实测进度见[开关比较](research/v08-profile.md)。
  - 证据绑定（已实现）：`[agent] binding` 默认开启，控制提示词里的绑定说明和 `[source sN]` 行，关闭时使用 v0.1 提示词。解析失败时，`[agent] binding_retries` 控制退回轮数（0 到 2），通过 `user_message`、`actor = system` 列出失败项。退回收益未证实，按 ADR-018 默认设为 0。配对结果见 [绑定评测](research/binding-eval.md)。
  - 计划（v0.3，可选，默认关闭，ADR-028）：计划即预先登记的分析方案；执行中偏离计划要写明原因，偏离记录留在事件里。人的批准不提升结论的可信度等级。
  - 研究线背景（ADR-031、041）：`[agent] program_context` 默认关闭。加入研究线的会话可通过 `read_program_context` 分页读取当前结论与决定；返回内容不参与证据别名或引文绑定。
  - 文献子任务（ADR-024）：空白上下文、已有权限、明确列出的文献工具，使用量计入父轮预算。子流与主对话分离，主会话只收到有限摘要和核对过的原文摘录。
  - Skills、项目笔记（ADR-023）：分开启用。先给 Skill 目录，正文和引用经工具按需打开；笔记保存在项目事件流，模型只能建议，作者保存后才跨会话生效。
- 入口：`bq run` 提问 → 循环 → 回答 → 自动审查（`review.review_answer`）；`bq review [--answer-file]` 审查会话最后一条回答，或审查外部（例如 Claude Code 经 MCP）写出的回答，证据都取自会话事件。

### 6.7 策略层 `policy/`

- 权限卡片：文件目录、代码执行、网络、连接器、外部 MCP。授权范围：一次 / 本会话 / 本项目 / 全局，可查看和撤销。
- 分级与路由联动见 §6.1；分级与工具联动见 §6.4 的 `classification_floor`。高分级项目使用远端模型的同意（ADR-065）只作用于模型路由，不是权限卡片的一种：它不随 `Ask / Auto / Full` 模式变化，也不放宽工具的分级检查。
- 审计是事件的投影（`audit_entries`），只追加；工作台有只读的审计页（ADR-026）。
- 密钥通过 `env:NAME` 引用解析（`policy/secrets.py`；`keyring:` 尚不支持），解析后的值只存在于 provider 客户端对象里并登记打码，禁止出现在事件、日志、异常信息中。

### 6.8 测试架构 【承重】

| 层 | 方式 | 联网 | 真实模型 | 真实 kernel |
|---|---|---|---|---|
| `core/` | 纯单元测试；投影重建一致性 | 否 | 否 | 否 |
| `models/` | 录制的 provider 响应（cassette）回放；键由规范请求算出并把 ULID 替换为占位符；`live` 测试走真实 provider | 否 | 否 | 否 |
| `runtime/` | 单元测试用 `FakeKernel`；`JupyterKernel` 测试标记 `integration` | 否 | 否 | 标记后是 |
| `connectors/` | 固定的真实响应样本；`live` 标记的测试每晚跑一次 | 标记后是 | 否 | 否 |
| `review/` | `evals/injected-errors/` 注入错误语料；确定性检查必须 100% 通过 | 否 | cassette | 否 |
| `agent/` | 端到端脚本，模型走 cassette，kernel 用 Fake | 否 | 否 | 否 |
| 评测 | Inspect AI 任务，真实模型，手动或定期触发 | 是 | 是 | 是 |

CI 默认只跑不联网、不调模型、不启 kernel 的测试。任何新模块合入前必须有对应层的测试。

### 6.9 服务与界面 `server/`、`web/`（v0.3 起，ADR-016）

- `server/`（FastAPI）只做两件事：读（事件和投影经 HTTP 提供，新事件经 SSE 推送）；写（把用户操作转成与 CLI 相同的调用：提问、批准计划、决定权限、打断、触发审查 / 重跑 / 独立重复）。它不写投影表，不直接执行工具。
- 【承重】界面状态 = 事件的函数。刷新页面、换一台设备打开，看到的东西相同。流式 token 是 SSE 瞬时帧，断线重连后从最近的事件 `seq` 续上。
- `web/`：以研究记录为中心。四个部分：记录（结论带状态标记）、证据抽屉（数字 → 代码、输出、输入 hash；引用 → 原文与高亮的原话）、活动流与输入框、卡片（计划、权限、审查）。
- 【承重】构建产物作为静态文件随 Python 包发布，用户不需要 Node。
- 前端：v0.3 至 v0.6 是随包发布的原生 JavaScript、HTML 和 CSS（ADR-021）；v0.7 起改为 `web/` 下的 React + TypeScript + Vite 工程，构建产物提交到 `src/bioquorum/server/web/`，CI 检查与源码一致（ADR-029）。每轮的选择写进 `turn_requested`，项目设置的修改写成事件；密钥不经过界面。
- 文件查看器依据产物类型懒加载；选区附于轮次引用，可从会话历史恢复。CAS 中的表格单元格、序列片段和同次运行的样本映射由服务端解析，模型只收到有界选段（ADR-042）。
- `compute_job_updated` v2 的可选字段 `cancellation_basis` 区分工作端证明尚未派发、管理员现场签认及常规调度取消；历史记录可缺省。见 [ADR-062](adr/062-compute-dispatch-recovery.md)。
- `turn_requested` v7 保存可选的脚本请求标识。旧事件升级为空；同会话使用相同标识和相同参数查询原轮次。[ADR-061](adr/061-python-sdk.md)
- `turn_requested` v6 保存可选的 `permission_mode`（`ask` / `auto` / `full`），v5 升级为空值（后端按 `ask` 处理）；工作台新建会话默认使用 `auto`，后续轮次沿用本会话上一轮记录值，且任何模式均不放宽数据分级、沙箱隔离与项目显式撤销（ADR-052）。
- `turn_requested` v5 保存可选的 `reasoning_effort`（`low` / `medium` / `high`），v4 升级为空值，表示服务商默认；`model_call_started` v2 记录实际发送的强度，v1 升级为空值。会话授权从 `permission_decided`（`scope = session`）推出，`session_permissions_reset` 之前的会话授权失效（ADR-051）。
- `turn_requested` v3 保存本轮引用及记录标识，v2 记录升级为空列表。引用只能解析到本会话或分叉继承的记录，来源和运行代码作为不可信数据传给模型。
- `turn_requested` v2 保存可选的 `worker_model`；v1 升级时填空，按角色默认路由。回答显示的模型由 `assistant_message.model_call_id` 关联成功的 `model_call_finished` 确定。
- 测试：组件测试不联网；端到端测试对着 cassette 模型和 `FakeKernel` 的服务端。
- 依赖方向：`cli → server → application → agent`；CLI 也直接调用 `application`。仅 `server` 可导入 FastAPI、Starlette 和 Uvicorn。

---

### 6.10 项目全生命周期上下文与 CRO 交接（v1.6 设计）

**记录归属。** 一个 Project 对应一个项目数据目录和权限边界。项目级事件流保存目标、里程碑、事项、合作方、委托和往来。研究线（Program）继续组织一个科学问题的会话、材料、运行、结论和决定。普通会话仍可独立存在。一家公司只有一名使用者时，CRO 的联系人和经办角色也能被记录，无需给予其登录或读取项目的权限。[ADR-031](adr/031-research-line.md) · [ADR-063](adr/063-project-lifecycle-context.md)

| 记录 | 固定的内容与来源 | 如何推进 |
|---|---|---|
| 目标、里程碑与工作事项 | 待回答的问题、作决定的条件、责任方、期限、前置事项、预期交付及验收条件。可引用相关研究线或科学决定 | 依次记录提议、确认和实际进展。调整范围或期限时指向前版，暂停、恢复或结项时登记原因及未了事项 |
| CRO 委托与往来 | 合作方与委托标识、约定的范围与版本。获准保存的报价、邮件、会议纪要按来源定位到具体条款或段落，分别标记估价、已批准投入和实际支出的依据。保留发生时间、登记时间和记录者 | Agent 提取待确认的承诺及分歧，负责人确认约定。后续更改关联原约定和依据，重复导入同一来源可识别 |
| 传输与交付 | 每次传输有稳定标识，绑定方向、对端、委托、清单修订和渠道回执。每项回交对应预期交付项及实际材料版本 | 区分已备妥、渠道已受理、对方已签收、交付有缺件、技术核验及科学验收。没有可靠回执时保留未知 |
| 科学证据与决定 | 复用材料版本、运行、结论修订及研究者决定。委托可以单独存在，需要时引用它所服务的决定 | 更正沿已有依赖找出受影响的图、结论及决定，也能由清单查出哪些合作方拿过旧版。是否重算、追加实验或通知对方分别留痕 |

**写入与重建。** `core/` 定义带版本的事件，`storage/projections/` 从事件重建当前状态。`application/` 为各入口提供同一读视图。写入分两类（ADR-068，§6.12）：负责人发起的控制事件（登记目标与事项、确认约定、确认清单、登记收发凭证、记录决定）由 `application/` 直接追加；Agent 发起的写入（提取待确认的承诺、起草委托）和事件日志之外的一切副作用（读取外部材料、经渠道派发）一律经 `tools.invoke()`。Agent 的提取结果是提议，负责人确认后才成为约定。并发修订须核对预期前版，导入重试以委托、来源记录和修订识别身份。内容相同或文件同名都不能合并两个独立委托。文件按留存许可进 CAS，沿用 `core/hashing.py` 和 `core/ids.new_id()`。旧项目中缺少的约定显示为未登记。实现时同步迁移、事件注册表和 §5.3。[ADR-040](adr/040-program-membership-and-material-versions.md) · [ADR-046](adr/046-v1-compatibility.md)

**组装一次上下文。** 项目工作台按事件生成来源可点开的简报。回答“上周为何决定等补件”时，固定所读各事件流的截止位置和材料修订，只使用当时可见的内容。回答“今天该做什么”时，重读后续变更，给出阻塞原因、负责方和下一步行动。按任务先选范围，再选与决定和未结事项有关的记录，返回有大小上限的条目、原记录引用、未覆盖项和下一页。工具回执记录本轮返回的条目和截止点。收到新交付或重开项目时，按当前时间和已登记事件计算逾期、部分交付及待决定项，Agent 可据此准备补件稿。原始大文件留在项目，外部文本按 `untrusted` 处理，分级与模型路由在读取时生效（高分级项目使用远端模型时须已有 ADR-065 的同意）。

新增的 Agent 简报工具有独立开关，起始默认关闭。负责人可指定项目事项或具体委托供本轮读取，研究线内容按获准范围选择。每轮按当前许可筛选原始引用、历史工具回执、受其影响的回答和压缩摘要，打开来源时重验。收窄范围后，无法确定出处的旧上下文不再回放，按获准记录重新组装。历史截止点限定可见的事实，读取权以本轮为准。既有 `read_program_context` 仍只读所属研究线，盲重复与受限子任务仅得其显式输入。简报中的测量或引文要成为科学结论，须回到原运行或原文完成绑定。上下文面板继续报告本轮模型用量与压缩情况。[ADR-014](adr/014-evidence-binding.md) · [ADR-041](adr/041-correction-and-handoff.md) · [ADR-044](adr/044-scoped-subtasks.md)

**跨组织传输。** 在负责人预览和确认前，先按用途和接收端筛选正文、可分享的字段及附件，固定版本与哈希。对端、用途、正文或附件有变动即形成新清单。生成或领取可带走的副本时检查当前项目分级、材料留存与披露许可、该清单的授权与撤销情况。仅供现场核验的资料遵守其元信息许可。确认只对指定清单生效，`Full` 工具权限不能代为签认。对远端模型的披露同意（ADR-065）与清单授权互不替代：同意把内容发给模型服务商，不等于授权发给合作方。研究线整包继续用于科研接手，对外交付包仅包含清单列出的内容。[ADR-052](adr/052-permission-modes.md) · [ADR-058](adr/058-institutional-sources.md)

首版由负责人在项目外用现有渠道收发，项目按登记的凭证区分本人确认发出、渠道受理和对方确认收件。可选渠道适配器先登记传输意图，在实际派发前重新核验清单授权、接收端、分级与来源许可，通过工具派发并以同一传输标识保存结果。重启或超时后先查询原请求，结果未知则保留待对账，避免二次发送。入站先匹配委托与清单，校验件数、哈希和版本，缺件、错版、冲突单列。更正指明被取代的材料版本，保留旧交付、旧决定和发出的副本。外部传输回执只证明其记载的动作，科学可信度仍按 §5.7 取得。[ADR-041](adr/041-correction-and-handoff.md) · [ADR-062](adr/062-compute-dispatch-recovery.md)

### 6.11 候选分子、领域检查与 PCC 关口（ADR-064、066、067）

**记录归属。** 项目之下，候选分子（Candidate）与研究线（Program）是两条不同的轴：研究线组织一个科学问题的会话、材料、运行和结论；候选分子组织一个分子在整个项目里累积的性质、风险和关口判定。一个候选分子的证据可以来自多条研究线，一条研究线也可以同时服务多个候选分子。两者都走项目级事件流。§6.10 的目标、工作事项和 CRO 委托挂在候选分子和关口之下，回答"这项委托服务于哪个候选的哪一关"。

| 记录 | 固定的内容与来源 | 如何推进 |
|---|---|---|
| 候选分子 | 项目内的实体，身份是 `core/ids.new_id()` 的 ID，不是序列。记录别名（每个带来源与时间）、谱系（亲本与差异位点）、创建依据。可以尚未测序，序列状态为"未测定" | 状态变化（在研、暂停、淘汰、晋级）追加事件并记原因。同一别名指向两个候选时作为冲突交给负责人，不自动合并；合并与拆分是带原因的事件，历史保留。可变区有任何变化即形成新候选并记亲本，负责人可带原因覆盖（ADR-067） |
| 构建体 | 一组确定的按链序列加分子格式（Fab、IgG、scFv、双抗的一条臂等）。序列内容哈希只用于比对 | 登记后不可变，序列不同就是另一个构建体。可变区相同、只换格式时，是同一候选的新构建体 |
| 批次 | 一次实际制备：表达宿主、日期、供应方，作为已登记材料的属性 | 随材料登记；更正沿材料版本链传播 |
| 性质测量 | 数值、单位、测定方法（保存原始写法和规范化后的值，换算是确定性的）、测定条件、来源材料版本或运行。挂在已知的最细一层：批次，不知道批次就挂构建体，再不知道就挂候选；缺的层级显示为未知，不猜 | 三条录入路径见下。同一性质的多次测定并列保存，不取代；更正沿 ADR-031 传播为待复核。等级由系统计算：来自运行的值用 §5.7，外部实测值用下面的实测阶梯 |
| 领域检查 | 编号方案、CDR 划分口径、检出的序列位点风险、跨记录的序列一致性（在构建体层面做） | 确定性计算，随构建体登记或按需重跑。结果与模型判断分列；未运行的检查显示未检查，不显示通过；未测序的候选显示"未检查：无序列" |
| 关口与清单 | 每一关要求的性质项、阈值或判定条件、所需证据等级（写明是 §5.7 还是实测阶梯的哪一级），以及阈值的出处 | 阈值由负责人按项目设定，模板值标为建议。系统按已登记证据计算缺项，指向具体性质。判定以候选为单位，显示每个值来自哪个构建体和批次。判定不改变可信度等级，淘汰与晋级由负责人记录 |

**1.6.1 已实现。** 工作台、CLI 和 SDK 使用同一项目读视图。候选即使没有序列也能登记。构建体保存按链的序列、格式、已知可变区及可选的来源材料版本；批次必须引用项目内的材料版本。差异位点按已声明可变区的亲本序列从 1 计数。合并保留原始归属，拆分可复原原 ID。重复哈希与别名冲突作为待判断项显示。每次写入携带读取时的项目台账修订号，同时登记派生候选与构建体在同一事务内完成。

性质注明实测、计算或预测，保留登记时的值与单位、来源定位、经办者和时间。引用一个运行时，数值和单位必须与成功运行中指定名称的结果一致。引用材料时，负责人确认具体材料版本及位置。模型经工具提交的提议单列，须由负责人确认。重复测量并列，补充或纠正归属另记事件。1.6.2 在此基础上加入实测等级、表格与 PDF 录入及更正传播。1.6.3 已加入按需领域检查。关口清单留到 1.6.4。[候选台账验收记录](release/v1.6-acceptance.md#candidate-ledger)

**实测阶梯（ADR-066，1.6.2 已实现）。** 外部测定没法"重跑一致"，所以另用一条阶梯，名称与 §5.7 不同，界面上不混用：

| 等级 | 条件 |
|---|---|
| 无出处 | 没有可定位的出处（手输的、模型说的、抽不出文本的扫描件） |
| 有出处 | 数值能定位到某个已登记材料版本里的位置：文件哈希 + 表名与单元格，或页码与逐字原文 |
| 可重算 | 原始数据（传感图、色谱、原始表）已登记，报告值由一次 run 从原始数据重算，在记录的容差内一致 |
| 独立测定一致 | 另一批次或正交方法的测定在负责人设定的容差内一致，由系统从已登记测量算出 |

等级是投影，不能手工指定。负责人的确认只确定"这个值属于哪个候选的哪项性质"，不提升等级。模型预测（结构、亲和力预测）不进这条阶梯，单列。§5.7 不变。

同一份汇总报告可以包含两个独立测定。系统保存单元格或页内引文定位，要求读数位置可区分，并核对不同制备批号或正交方法的依据。重算时核对注册原料、成功运行的文件输入、代码哈希、命名输出和工具基于同一份原始字节独立得到的结果。缺少独立复算记录时仍可保留比较和容差，单凭输入声明、文件读取或输出相符均不能升级。跨研究线或路径不符的相同内容哈希不会替代这些核对。工作台和 CLI 共用项目修订号及原子写入；重放可重建同样的导入记录、证据等级和待复核原因。

**录入的三条路径（ADR-066）。**
- 结构化表格（CSV / XLSX）：对一种交付模板确认一次"列 → 性质 / 单位 / 候选标识"的映射，之后由工具确定性提取，每个值带单元格定位，直接进入"有出处"，不逐项确认。映射带版本。
- PDF 等非结构化材料：模型提议，每个值附页码和逐字摘录；系统机械核对"数字出现在摘录里、摘录出现在该材料版本的抽取文本里"（与 §6.5 第 6 条的引用同一规则）。核对不过的不写入并如实列出。核对通过的值直接写入并标为"归属待确认"，不阻塞 Agent 继续工作；台账与关口计算照常列出并带标记，负责人事后按批确认或改正归属，可剔除行。模型提议使用独立开关 `pdf_measurement_proposals`。在合成报告上分别评测数值提取与归属，默认关闭（ADR-018）。
- 扫描件等抽不出文本的材料：只能记为无出处，并附材料指针。

**写入与重建。** `core/` 定义带版本的事件，`storage/projections/` 重建候选分子台账与关口状态。`application/` 为 CLI、工作台和 SDK 提供同一读视图。写入分两类（ADR-068）：负责人发起的控制事件（登记候选与别名、合并与拆分、确认列映射、确认或改正提议值的归属、设定阈值、记录淘汰与晋级）由 `application/` 直接追加；模型发起的写入（提议性质值）和工具的确定性提取一律经 `tools.invoke()`。模型的提议在负责人确认之前不进入台账。性质值、实测等级与关口判定都是投影，可删掉重建。构建体的序列按 `core/hashing.py` 取内容哈希作为比对依据，不作身份；ID 用 `core/ids.new_id()`。实现时同步迁移、事件注册表和 §5.3。

**1.6.3 已实现。** 工作台和 CLI 通过项目级工具核对构建体与所绑定的 FASTA，独立 MCP 入口仅接收调用者给出的序列。二者共用同一套科学层规则，经工具调用事件留存输入和结果，无新增领域事件。返回的区间、编号、位点和覆盖范围绑定所选方案与规则版本。检查只供复核，不写入性质或提升 §5.7 等级。[ADR-070](adr/070-antibody-sequence-checks.md) · [验收与局限](release/v1.6-acceptance.md#antibody-checks)

**领域检查的边界。** 编号、CDR 划分和位点风险是确定性的字符串与规则计算，放在科学层，可单独作为 MCP 工具暴露（原则 1、4）。结构预测、亲和力预测和序列生成属于外部能力，经计算作业（ADR-060）调用，结果作为模型预测保存，与实测证据分列呈现（§5.7 不因预测升级）。检查依赖的第三方包按 ADR-003 逐个说明理由。

**上下文装配。** Agent 读取候选台账沿用 §6.10 的范围与开关规则：按本轮获准的候选分子或关口分批取用，返回有大小上限的条目、原记录引用和未覆盖项。台账中的测量要成为科学结论，仍须回到原运行或原始材料完成绑定（ADR-014）。盲重复与受限子任务只得其显式输入。

### 6.12 应用层与 SDK `application/`、`sdk/`（ADR-068、061）

- 【承重】`application/` 是 CLI、工作台、SDK 共用的组装与控制层。它做四件事：轮次的发起与恢复（提问、打断、从事件恢复中断的轮次，ADR-043）；项目设置与扩展库；各入口共用的读视图（记录、用量、上下文面板、研究线、材料）；验证与重算流程的编排（审查、重跑、独立重复、研究包导出、方法比较、外部计算作业）。
- 【承重】两类写入：
  - 人发起的控制事件（提问、设置、决定、归档、同意、对模型提议的确认）由 `application/` 直接追加到事件日志，actor 为 `user` 或 `system`。
  - 模型发起的任何写入，以及事件日志之外的一切副作用（执行、联网、文件、外部服务），一律经 `tools.invoke()`。重跑、重算、比较和计算作业在 `application/` 里编排，实际执行同样走 `invoke()`。
  - 调用模型的一层把模型的输出记进事件（回答、计划草稿、审查发现，actor 为 `agent` 或 `reviewer`）。这是原则 2 的记录，不算模型改动项目状态；模型要改变项目状态只能通过工具调用。
- 【承重】`application/` 不写投影，不 import SQLAlchemy、Pydantic AI、jupyter_client、MCP SDK、FastAPI（§2 的契约强制）。科学规则和领域规则不放在这里，放在 `core` 或科学层。
- 【可调】模块按用例拆分，单个模块超过约 600 行时拆。轮次入口保留在 `controls.py`，问题与计划校验由 `turn_requests.py` 负责，进程恢复由 `recovery.py` 负责。`workspace.py`、`verify.py` 仍在下次触碰时拆，不为拆而拆。
- `sdk/`（ADR-061）与 CLI、工作台同属入口层，只 import `application` 与 `core`。`async with open_project(path)` 期间持有项目锁；公开调用返回冻结的数据对象和稳定错误码；接口版本是整数，独立于发行包版本。SDK 没有自己的写入路径，权限、分级和归档规则与其他入口相同。SDK 脚本不能代替负责人给出 ADR-065 的同意，只沿用已有的同意。
- `server/` 的边界见 §6.9：把 HTTP 请求转成 `application/` 的调用，不写投影，不直接执行工具（ADR-016）。

---

## 7. 扩展点

| 扩展 | 方式 | 难度 |
|---|---|---|
| Skill | 一个 SKILL.md 文件夹（Agent Skills 标准） | 最低 |
| Connector | 配置 MCP Server；内置连接器通过 ToolSpec 注册 | 低 |
| Review check | 实现 `Check` 协议并在 review 的 checks 中组装 | 中 |
| Model provider | 任何 OpenAI 兼容接口直接配置；特殊协议走 Pydantic AI provider | 中 |

查看器随前端注册表编译。v1.x 的扩展边界和迁移规则见[兼容规范](compatibility.md)与 ADR-046。

---

## 8. 安全模型（摘要，完整内容见 SECURITY.md）

- 威胁：模型生成的代码误删或篡改数据；prompt injection 经工具返回内容导致数据外泄；第三方依赖或 MCP 服务器被投毒。
- 从 v0.1 起的防护：权限卡片 + 目录授权 + 审计 + untrusted 标记 + 分级路由硬拒绝。模型路由的硬拒绝在 v1.6 改为"未经负责人明示同意即拒绝"（ADR-065）；工具的分级检查仍是硬拒绝，没有同意这条路。
  - v0.1 验收中实测到：worker 会在 `python_execute` 里用 `requests` 自己联网（下载全文），绕过 `invoke()` 的网络权限和分级检查。提示词里的要求不是安全控制，所以有了下一条。
- **kernel 隔离（已实现，ADR-017，`runtime/sandbox.py`）**：kernel 在 bubblewrap 里启动，空网络命名空间，所有分级默认不能联网；项目目录可读写，数据目录和环境只读，其余不可见；环境变量清空后只设白名单；`.bioquorum/` 不可见，`bioquorum.toml` 和 `.git` 只读。隔离不可用时，`public` 项目带明确提示运行，`internal` / `confidential` 项目拒绝启动 kernel。`public` 项目可由用户在配置里明确开启 kernel 联网。每个 `run_started` 事件记录当次的隔离方式。完整边界见 [SECURITY.md](../SECURITY.md)。
- 已补上的部分（ADR-026）：可选的 HTTPS 出站白名单代理（`bq egress`）、外部 stdio MCP 服务器的离线进程隔离（`isolated = true`）、macOS 上经 `[kernel] macos_sandbox` 显式启用的 `sandbox-exec`（运行记录显示 `seatbelt`）、容器镜像。这些都是 `runtime/`、`mcp/`、`policy/` 内部的实现，不改变其他层的接口。Windows 没有 kernel 沙箱。

---

## 9. 让架构可执行的机制

架构只写在文档里是守不住的，以下机制和代码一起进第一个 commit：

1. **`AGENTS.md`**（`CLAUDE.md` 用 `@AGENTS.md` 引用它，所有 AI 协作者共用一份）：指向本文和 `docs/adr/`；列出由 §1 承重原则得出的不可违反规则；要求新模块先写测试；要求改动承重决定先写 ADR；记录环境约束、踩过的坑和评测纪律。
2. **import-linter 契约**写在 `pyproject.toml`，覆盖 §2 的全部规则（现为 10 条，与 §2 的编号一一对应）；pre-commit 和 CI 都跑。
3. **`core/` 先于一切功能实现**，§5 的每个模型都有测试；投影重建一致性测试从第一天起存在。
4. **`docs/adr/NNN-title.md`**：每条不超过一页，格式为"背景 / 决定 / 后果"。已决定的事不在会话中重新争论，要改就新增 ADR。
5. **pre-commit**：ruff（检查与格式化）、pyright、import-linter、`pytest tests/unit`。

---

## 10. 未来方向（备注，不构成约束）

2026-11-29，以下保留早期架构设想。1.0 后各项进入开发的顺序、复用边界和验收条件见[后续开发计划](post-1.0-roadmap.md)。

> 2026-11-20：下面多数条目已排进 [ROADMAP](../ROADMAP.md) 的 v0.7 至 v0.12（R kernel、覆盖台账、研究线、查看器、并行子任务、Specialists）。ADR-028 至 032 引入的事件类型在实现时加入 §5.3；在那之前 §5.3 只列已注册的类型。

- **Specialists**：markdown 定义的子 agent，可单独配模型和权限，支持并行（§6.6 的子任务机制稳定之后）。
- **稳健性检查**：对记录在案的分析选择（阈值、过滤、检验方法）换成其他合理取值重跑，看结论是否还成立。
- **工具结果进 kernel**：数据库工具的返回可在 kernel 里按调用别名读取，数值经 `bq.value` 声明后再引用。
- **code-action 降级**：对 tool call 能力弱的模型，改为直接生成 Python 代码调用工具。
- **查看器**：Mol*（3D 结构）、RDKit.js（分子）、igv.js（基因组）。
- **远程算力**：SSH、Slurm、Modal；**桌面应用**：Tauri；**团队版**：Postgres、SSO。

---

## 11. 架构决策记录（ADR）索引

详见 `docs/adr/`。

| 编号 | 决定 |
|---|---|
| 001 | 后端只用 Python |
| 002 | 事件日志是唯一写入路径，其余表为投影 |
| 003 | 自有规范消息格式，Pydantic AI 类型只在 `models/` 内出现 |
| 004 | 不内置 LiteLLM |
| 005 | 一份工具定义同时生成 agent 工具和 MCP Server |
| 006 | `tools.invoke()` 是唯一执行咽喉 |
| 007 | 工具返回内容默认 untrusted |
| 008 | ULID 作为 ID，SHA-256 作为哈希，Run 身份由 code、env、inputs 三者决定 |
| 009 | Jupyter 协议作为 kernel 实现，但以 `Kernel` 接口隔离 |
| 010 | 研究包 manifest 从 v0.1 起存在，字段只增不删 |
| 011 | ~~reviewer 默认与 worker 不同家族~~（被 013 取代） |
| 012 | ~~Web UI 推后，CLI 与 MCP Server 为首批入口~~（被 016 取代） |
| 013 | reviewer 按审查能力选择，家族多样性改为可选 |
| 014 | 结论在写出时绑定证据 |
| 015 | 可信度阶梯与独立重复 |
| 016 | 以研究记录为中心的 Web 工作台，提前到 v0.3 |
| 017 | kernel 在 OS 级隔离里运行，网络默认关闭 |
| 018 | harness 的每个机制可单独开关，并用评测上的提升说话 |
| 019 | 运行预算、压缩与 CLI 流式进度 |
| 020 | SQLite 数据库迁移 |
| 021 | 本地工作台、计划和会话分叉 |
| 022 | 重跑、盲重复与研究包 |
| 023 | 项目 Skills 与跨会话笔记 |
| 024 | 有限的文献检索子任务 |
| 025 | 证据、计算输入和模型图片的交接 |
| 026 | 私有部署的出站、隔离和审计边界 |
| 027 | [审查、重放与研究包的一致性](adr/027-review-and-replay-integrity.md) |
| 028 | [Agent 先调查并给出判断，人在分歧和投入上决定](adr/028-agent-leads-investigation.md) |
| 029 | [工作台前端改用 TypeScript 组件并随包发布构建产物](adr/029-built-frontend.md)（取代 021 的前端部分） |
| 030 | [覆盖台账](adr/030-coverage-ledger.md) |
| 031 | [研究线：比会话活得更久的结论、材料和决定](adr/031-research-line.md) |
| 032 | [推荐配置组合，以及与通用 Agent 的两天对照](adr/032-default-profile-and-comparison.md) |
| 033 | [工作台上传与独立离线示例](adr/033-workbench-files-and-example.md) |
| 034 | [工作台的项目导航与研究面板](adr/034-workbench-project-navigation.md) |
| 035 | [工作台偏好与研究设置](adr/035-workbench-preferences.md) |
| 036 | [项目 Skills 和 MCP 连接器管理](adr/036-project-extension-library.md) |
| 037 | [对话旁的结果阅读区与可调整侧栏](adr/037-result-reader.md) |
| 038 | [v0.8 新项目的推荐配置](adr/038-v08-recommended-profile.md) |
| 039 | [双语言内核、文件交接和重跑](adr/039-bilingual-kernels.md) |
| 040 | [研究线归属与材料版本的身份](adr/040-program-membership-and-material-versions.md) |
| 041 | [研究线更正、重算与接手](adr/041-correction-and-handoff.md) |
| 042 | [按需加载本地文件查看器与可回放的选区](adr/042-artifact-viewers.md) |
| 043 | [从事件记录恢复中断的研究轮次](adr/043-turn-recovery.md) |
| 044 | [有权限上限的并行子任务](adr/044-scoped-subtasks.md) |
| 045 | [按角色评测和记录模型回退](adr/045-role-evaluation-and-routing.md) |
| 046 | [v1.x 的兼容边界](adr/046-v1-compatibility.md) |
| 047 | [项目设置与工作台回收站](adr/047-project-lifecycle.md) |
| 048 | [工作台模型连接与 ChatGPT 套餐](adr/048-model-connections.md) |
| 049 | [更改已有项目的数据分级](adr/049-project-reclassification.md) |
| 050 | [Public 项目的内置研究数据库](adr/050-public-research-default.md) |
| 051 | [输入区的模型、推理强度与权限控制](adr/051-composer-controls.md) |
| 052 | [输入区权限模式分级（Ask / Auto / Full）与授权记录收拢](adr/052-permission-modes.md) |
| 053 | [会话归档与恢复（不做单条会话物理删除）](adr/053-session-archive-and-restore.md) |
| 054 | [受控的项目隔离环境装包（`install_packages`）](adr/054-isolated-package-install.md) |
| 055 | [环境清单、认证与敏感运行记录](adr/055-environment-and-sensitive-records.md) |
| 056 | [1.0 后的交付顺序与评测方法](adr/056-post-v1-priorities.md) |
| 057 | [固定方法比较与运行证据](adr/057-method-comparisons.md) |
| 058 | [机构来源的只读许可与材料修订](adr/058-institutional-sources.md) |
| 059 | [冻结证据与假设修订](adr/059-hypothesis-revisions.md) |
| 060 | [外部计算作业与支出预留](adr/060-compute-jobs.md) |
| 061 | [研究脚本使用的 Python SDK](adr/061-python-sdk.md) |
| 062 | [外部作业中断后的派发与恢复](adr/062-compute-dispatch-recovery.md) |
| 063 | [单人研发项目的全生命周期上下文](adr/063-project-lifecycle-context.md) |
| 064 | [收窄到抗体发现：候选分子作为一等记录](adr/064-antibody-vertical.md)（取代 028 的范围条款、056 与 063 的交付顺序；第 2 条被 067 修订，第 3、5 条的"证据等级"被 066 修订） |
| 065 | [高分级项目使用远端模型须有负责人的明示同意](adr/065-remote-model-consent.md)（修订原则 10 与 §6.1 的路由规则） |
| 066 | [实测数据的证据等级与录入](adr/066-measured-evidence-ladder.md)（修订 064 第 3、5 条，1.6.2 已实现） |
| 067 | [候选分子的身份：候选、构建体、批次](adr/067-candidate-identity.md)（修订 064 第 2 条，1.6.1 已实现） |
| 068 | [application 层的职责与两类写入](adr/068-application-layer.md) |
| 069 | [复核实测重算、撤权与恢复边界](adr/069-evidence-and-recovery-boundaries.md) |
| 070 | [抗体序列的按需检查与适用范围](adr/070-antibody-sequence-checks.md) |
