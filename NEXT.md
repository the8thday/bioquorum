# 下一步（给回来的作者和任何 AI 协作者）

> 更新于 2026-12-07（当日第三次）。产品范围是**抗体发现至 PCC**；v1.6 改为七步，从 1.6.0 开始。每次会话结束时更新本文件，让它始终回答“现在做到哪了、下一步干什么”。
> 接手的 AI（Claude Code、ChatGPT / Codex……）先读 `AGENTS.md`，再读 `docs/DESIGN.md`、本文件、`ROADMAP.md`、`docs/ARCHITECTURE.md`、`docs/adr/`。

## 现在的状态

产品范围是抗体发现至 PCC，候选分子是项目下的一等记录（[ADR-064](docs/adr/064-antibody-vertical.md)）。v0.1 至 v1.5 的代码已完成，源码版本 `1.0.0rc1`；v1.6 的七步均待实现。2026-12-07 做了设计评审，新增四条决定：高分级项目使用远端模型须有负责人的明示同意（[ADR-065](docs/adr/065-remote-model-consent.md)）、实测数据的证据等级与录入（[ADR-066](docs/adr/066-measured-evidence-ladder.md)）、候选分子的身份（[ADR-067](docs/adr/067-candidate-identity.md)）、application 层的职责与两类写入（[ADR-068](docs/adr/068-application-layer.md)）。当天三轮都只改了文档，没有动代码；10 条 import-linter 契约通过（`uv run lint-imports`）。

## 下一步

**1.6.0 远端模型的明示同意（ADR-065）**，然后按编号做 1.6.1 至 1.6.6。各步内容见 [ROADMAP.md](ROADMAP.md) §3 和[详细步骤](docs/post-1.0-roadmap.md)。

1.6.0 先写离线测试，再写实现：

1. 没有同意时，confidential 项目调用远端模型仍被拒绝，并记审计。
2. 同意后可以调用；事件里有谁、何时、哪个 provider、当时的分级。
3. 撤销后再次被拒；项目分级上调或 provider 端点主机变更后原同意失效，再次被拒。配置里列了 confidential 的非本机端点仍需同意，本机端点不需要。
4. 回退链只含已同意的 provider，不落到未同意的远端。
5. `Full` 权限模式、Agent、子任务、SDK 都不能代签。
6. 工具分级与沙箱的现有测试一条不改地通过；旧项目夹具读取正常。

承重约束：

- 只有人能同意。按“项目 × provider”提醒一次，同意与撤销都是事件，状态只从事件推出。
- 人发起的同意与撤销由 application 直接追加事件（ADR-068）；模型发起的写入照旧走 `tools.invoke()`。
- 范围只限模型路由。工具分级、沙箱、跨组织传输授权不变。
- 密钥不进事件、日志、异常信息。
- 新事件类型要同步 `docs/ARCHITECTURE.md` §5.3 的表格，`tests/unit/core/test_events.py` 会检查两者一致。

涉及 `core`（事件）、`storage/projections`、`models/routing`、`application`、`server`、`web`、`cli`。全部离线测试，不调真实模型。

## 节奏规则

三周里从 v0.1 做到 v1.5，但作者的一周真实试用（1.0.8）、机构实测（1.2.3）、真实 GPU（1.4）、1.3.3 盲评都还没做，建得比验证快。从 v1.6 起：

- 各步按编号连续做，不等作者试用（作者 2026-12-07 定为不阻塞）。作者在真实抗体工作里用过后，把结果记进 `docs/release/`；1.6.6 验收前每一步都要有记录。
- v1.6 验收（1.6.6）通过前，不开 v1.7、v1.8 和任何新方向。
- 验收用的数据：作者的真实抗体项目在 1.6.0 完成后可以用远端模型；离线测试夹具继续用公开分子（HER2 / 曲妥珠单抗，见 [示例记录](docs/research/v11-scenarios.md)）。

## 还欠着的验收

| 编号 | 卡在什么条件上 | 记录 |
|---|---|---|
| 1.0.1 | 作者科学签收；Claude Code 经 MCP 调用工具后对同一会话执行 `bq review`；跨物理机器重跑（跨系统两次在 DESeq2 输出哈希处失败，保留原判）；Linux Ollama 专项已延期 | [验收矩阵](docs/release/v1.0-acceptance.md) |
| 1.0.3 | 发行流水线的干净安装与 Docker 镜像验收待运行；PyPI 名称、权限和发布由作者处理 | [验收矩阵](docs/release/v1.0-acceptance.md) |
| 1.0.5 | 同一 TYK2 案例的锁定 Linux 盲重复和第二台物理主机 | [案例与录像](docs/demo-v1.0.md) |
| 1.0.8 | 作者选一项真实工作连续试用一周；目前只有数次文献调研的使用记录 | [试用记录](docs/release/v1.0-author-trial.md) |
| 1.2.3 | 没有可用的授权机构只读环境；验收器已备好，机构实测数为 0 | [所需条件](docs/release/v1.2-acceptance.md#123-机构实测条件) |
| 1.3.3 | 协议和预留题已冻结；需要可用凭据、获批的费用上限和独立评审 | [盲评操作与边界](docs/research/v1.3-hypothesis-eval.md) |
| 1.4 真实 GPU | 需要获准的 GPU 主机、模型和权重；之后按 SSH、Slurm、限额云依次签收，真实云提交保持关闭 | [后端验收矩阵](docs/release/v1.4-acceptance.md) |

1.1 的科学判读与工作台观感也还待作者复核（[1.1 验收](docs/release/v1.1-acceptance.md)）。

## 需要作者做的事

1. **PCC 关口模板的阈值。** 每一关看哪些性质项、阈值取多少由作者按项目设定。1.6.4 开工前我先起草一版行业通行模板，标明出处，交作者修改。起点文献和核对要求写在路线图 1.6.4 里（Jain 等，PNAS 2017）。
2. **1.0.8 一周试用。** 选一项真实工作连续用一周，问题记进[试用记录](docs/release/v1.0-author-trial.md)。
3. **提交与推送。** 今天的文档改动都在工作区，未提交。

## 已知但没处理的小问题

- 沙箱 kernel 启动时往终端打印 ipykernel 的 “NOTE: When using the `ipython kernel` entry point…”，应收进日志。未核实：`runtime/jupyter.py` 和 CHANGELOG 里没找到对应处理。
- 思考模式的 DeepSeek reviewer 很慢，长回答的审查可能要几分钟。未核实。
- 模型爱把原话堆在段尾，抽结论时数字和原话被拆开；提示词加过一句，效果没有评测。未核实。
- `download_file` 只限 public 项目（代码里仍是 `classification_floor=PUBLIC`），internal / confidential 项目取不了公开数据；要放开需新 ADR。
- 原话的来源只能是本会话的工具结果，kernel 里读的本地文件不能当原话来源。未核实。
- `bq.value` 只收标量（整数、浮点数、短字符串）。
- Docker 容器里没有 kernel 隔离（宿主机限制非特权用户命名空间），confidential 项目会正确拒绝。

## 接手第一件事

```bash
uv run pytest && uv run lint-imports && uv run ruff check . && uv run pyright
```

更早的交接记录、各版本验收过程和旧的文档地图见[历史存档](docs/archive/NEXT-history-2026-12-07.md)。
