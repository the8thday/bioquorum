# v1.4 作业提交、恢复和结构产物

这次离线验收使用仓库已收录的 PDB 1N8Z 链 C 序列。测试夹具构造一行查询序列的 A3M，返回带有模拟标记的两个原子坐标和 `confidence: null`。每一步重新启动 CLI，项目和工作端分别从磁盘恢复。调度与预测采用替身。复验结果保存在[验收记录](../examples/v1.4/acceptance.json)，执行边界见 [ADR-060](adr/060-compute-jobs.md)。

## 本机复验

在仓库根目录执行。未指定 `--workdir` 时，程序使用临时项目。指定的目录需要为空，以便保留独立的输入、项目和工作端记录。

```sh
uv run python evals/v1_4_compute.py --workdir /tmp/bq-compute-trial --report /tmp/bq-compute-report.json
```

已安装前端 Playwright 和 Chrome 的环境可增加 `--browser`。该检查打开打包的工作台，用 Mol* 选中模拟的 C 链第 1 个残基，核对坐标画布。基础复验核对结构查看器入口、下载字节、研究包清单以及作业提交记录。

程序在临时操作员目录中放入测试工作端，只为新建的公开试验项目配置目标。使用真实 CLI、子进程标准输入输出、作业落盘、散列验证和会话导出。夹具先丢弃启动请求，客户端显示 `unknown`，此时查询仍未派发。再次执行同一作业的 `submit` 会查询已暂存记录并启动。模拟调度器已接收时，夹具再丢弃回执，第三次提交按原身份查回完成状态。核对全程只发生一次调度。收取两次后输出哈希和事件修订应相同。会话附加两次、重建投影、导出研究包后，仍能找到同一份结构和置信度文件。

## 在已配置的真实工作端使用

1. 新建或打开公开项目。用 `bq project show -C /path/to/project` 读取项目 ID。在该项目的工作台创建会话，上传允许外发的 FASTA 和预计算 A3M 两个文件并选择 public 分级。会话页面 URL 中的 `session` 是后续附加的目标会话 ID。工作台上传接口 `POST /api/sessions/{sid}/artifacts?name=...&classification=public` 的响应，以及 `GET /api/sessions/{sid}/artifacts` 的文件行，都有完整的 `hash`。输入规划使用这个值。
2. 由操作员在用户级 `~/.bioquorum/config.toml` 增加实际获授权的目标，分别填写本人的项目 ID 和主机别名。配置文件应位于研究项目之外。下面是本机工作端的示例。

```toml
[compute_targets.lab]
backend = "local"
instance = "lab-workstation"
local_projects = ["PROJECT_ID"]
concurrency = 1
```

3. 在工作端配置 `~/.bioquorum/compute-worker.toml`，指定绝对路径的 `spool`、经核验的 Apptainer SIF 文件 `image` 及其 `image_sha256`、`weights` 和 `weights_sha256`、模型标识 `model`、`max_timeout_s` 和 `memory_mb`。镜像中需要有 `/usr/local/bin/bq-predict`。它从 `/bq/input/sequence`、`/bq/input/msa`、`/bq/weights` 读取输入，向 `/bq/output/` 写出 `prediction.cif` 和 `confidence.json`。配置 SSH 后端时，`instance` 是已配置的 SSH 主机，远端需要可运行 `bioquorum-compute-worker`。Slurm 还需要操作员提供分区和可用 GPU 队列。
4. 将下列字段写入 `spec.json`，用实际上传摘要、模型及 MSA 数据库版本替换说明文字。权重摘要、模型名须与工作端一致。

```json
{
  "model": "OPERATOR_MODEL_VERSION",
  "weights_sha256": "REPLACE_WITH_64_HEX_WEIGHT_DIGEST",
  "inputs": {
    "sequence": "REPLACE_WITH_UPLOADED_FASTA_DIGEST",
    "msa": "REPLACE_WITH_UPLOADED_A3M_DIGEST"
  },
  "msa_source": "DATABASE-AND-RELEASE",
  "timeout_s": 600
}
```

5. 在项目中执行以下命令。由第一条命令取得 `JOB_ID`。重开终端或工作台后可用 `compute list` 找回它。需要停止一个已发起的作业时，运行 `bq compute run cancel JOB_ID`，再执行 `inspect` 确认结果。

```sh
bq compute plan spec.json lab
bq compute run submit JOB_ID
bq compute list
bq compute run inspect JOB_ID
bq compute run collect JOB_ID
bq compute show JOB_ID
bq compute attach JOB_ID SESSION_ID
bq export SESSION_ID
```

工作台进入该会话的 Artifacts，打开 `prediction.cif`，可同时下载 `confidence.json`。会话研究包里的 `conversation.jsonl` 保留关联的作业 ID、冻结输入、来源修订、环境和两个输出摘要。验收脚本验证包中实际文件的 SHA-256。真实 GPU 预测、受限序列的隔离、SSH/Slurm 调度及云账单分别需要对应环境实测。本次记录中的主机缺项及测试范围可在验收 JSON 中查看。
