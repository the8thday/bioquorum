# 下一步（给回来的作者和任何 AI 协作者）

> 更新于 2026-12-12。产品范围是**抗体发现至 PCC**。v1.6 下一步是 1.6.4。每次会话结束时更新本文件，让它始终回答“现在做到哪了、下一步干什么”。
> 接手的 AI（Claude Code、ChatGPT / Codex……）先读 `AGENTS.md`，再读 `docs/DESIGN.md`、本文件、`ROADMAP.md`、`docs/ARCHITECTURE.md`、`docs/adr/`。

## 现在的状态

2026-12-12 已完成 1.6.3 本机工程验证。工作台和 CLI 按构建体检查编号、CDR、五类序列风险与 FASTA 一致性。独立 MCP 只处理调用者提供的序列。预留集 8 条链中 1 条未能定位，1 条轻链的两套外部参考不一致，分歧保留。结果不升级证据等级。[验收与复验](docs/release/v1.6-acceptance.md#antibody-checks) · [ADR-070](docs/adr/070-antibody-sequence-checks.md)

2026-12-12 修复了 [CI #38](https://github.com/the8thday/bioquorum/actions/runs/48917059283) 暴露的新建会话焦点问题。新草稿打开后，输入框保持键盘焦点，过期的导航回调不会再把焦点移到标题。项目和文件上传两组浏览器测试都在本机复现了问题，修复后通过。回归测试也覆盖了上传附件后再次新建会话的情况。

2026-12-12 已完成 1.6.2 提交 `8cc52db` 之后的复核修复，覆盖 `c93b476` 至 `8cc52db` 的 7 项 P1、9 项 P2，以及旧版脱敏、机构在途撤权和 CI 格式问题。默认后端 1,138 项、前端 46 项、Chrome 22 组、离线集成 22 项通过。10 项 Linux 专属用例在本机跳过。旧报告未重新提取，缺少独立复算记录的运行不再凭数值匹配升级。[复核与复验记录](docs/release/code-review-2026-12-12.md) · [ADR-069](docs/adr/069-evidence-and-recovery-boundaries.md)

v0.1 至 v1.5 的代码已完成，源码试用版为 `1.0.0rc1`。1.6.0 已完成本机离线工程验证。负责人可以在工作台或终端审阅远端模型端点，授予或撤销披露同意，并按授权事件查回调用。SDK、审查、子任务和回退使用同一模型路由。机密项目还须在该 provider 的配置里明确列出 `confidential`。真实项目试用待记录。[操作与安全边界](SECURITY.md#data-classification) · [1.6.0 验收记录](docs/release/v1.6-acceptance.md)

1.6.1 已实现项目级候选台账。工作台和 CLI 可登记候选、构建体、实际制备批次与有来源的性质，SDK 可读取同一批记录。从公开 HER2 案例的 Fab 构建体可查回原 FASTA 和结构界面统计运行。[1.6.1 验收与复验步骤](docs/release/v1.6-acceptance.md#candidate-ledger)

1.6.2 已接入实测报告。已登记的表格可复用版本化列映射，PDF 提议须通过页码、原文与数值核对。台账保留批次、原始写法和证据等级。负责人能按批改归属，回到被修订的材料查看受影响的性质。[录入、评测与复验步骤](docs/release/v1.6-acceptance.md#measured-evidence)

## 下一步

**1.6.4 PCC 关口清单与缺项计算。** 先核对 Jain 等 2017 年原文及补充材料，起草注明出处和未核对项的模板供作者修改。保留项目自定阈值、证据等级和负责人决策的边界。[详细步骤](docs/post-1.0-roadmap.md)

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
3. **1.6.0 真实试用。** 在实际项目中核对端点与发送范围、授予再撤销同意，并将使用反馈补到 1.6.6 验收记录。
4. **1.6.1 真实试用。** 选一个实际项目的克隆号和一次制备，试着找回某次测量用的批次、报告版本与发生过的身份修订，留下具体使用记录。
5. **1.6.2 真实试用。** 用一份实际 CRO 表格和一份 PDF 对照人工核对记录，保留被拒行、归属更正和需回查来源的例子。
6. **1.6.3 真实试用。** 用一条已知编号的实际构建体核对 CDR、序列标记、来源比对和未检查项，记录分歧与负责人判断。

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
