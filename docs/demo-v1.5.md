# 用 Python 回看标签更正前后的测量

公开入口为 `bioquorum.sdk`，接口版本 `API_VERSION == 1`。示例使用已有的合成标签更正项目，读取两次已登记的计算。运行需要 Python 3.12 或更高版本，以及本轮源码或由它构建的 wheel。

## 运行离线示例

在仓库根目录执行以下命令。使用新目录解压，项目副本会保存两份导出的研究包。

```sh
study=$(mktemp -d)
unzip -q examples/v1/projects/correction.zip -d "$study"
uv run --no-sync python examples/v1.5/read_correction.py "$study"
```

脚本会输出两条记录。初版标签对应的 `control_mean` 为 **3.0 AU**，更正版为 **8.0 AU**。脚本先从回答绑定取得运行 ID，再读该运行的输入哈希，据此选中材料的确切版本。每行包含材料版本 ID、输入哈希、回答 ID、运行 ID、数值、单位及研究包路径。[示例脚本](../examples/v1.5/read_correction.py) · [原始项目](../examples/v1/projects/correction.zip)

在 notebook 中可直接使用已有的 asyncio 事件循环。将下面的目录换成解压后的项目目录。也可传入项目中已有的子目录；路径不存在时，SDK 返回 `not_found`。

```python
from bioquorum.sdk import open_project

async with open_project("path/to/project") as project:
    for session in project.sessions():
        for measured in project.values(session.id):
            print(session.title, measured.name, measured.value, measured.unit, measured.run_id)
```

在打开项目的同一个事件循环中使用该对象。其他线程或事件循环需要先等待当前项目关闭，再自行打开。退出上下文会等待已经开始的导出结束，关闭本进程的会话内核、中断仍在运行的研究轮次并释放项目锁。如需稍后接手，保存会话和轮次 ID。已经打开该项目的工作台也持有这把锁。

## 公开调用

| 用途 | 调用及返回内容 |
|---|---|
| 打开项目 | `async with open_project(path) as project`，读 `project_id` 和 `classification` |
| 查会话和研究线 | `sessions(include_archived=False)` 返回会话 ID、标题、归档标志；`programs()` 返回研究线 ID 和名称 |
| 查候选台账（1.6.1） | `candidate_ledger()` 返回项目当前修订的只读快照，含 1.6.2 的模板、报告导入、实测等级与待复核标记；`candidate(candidate_id)` 按现行或历史 ID 返回候选详情、来源和修订历史。旧项目的候选集合初始为空 |
| 选输入 | `materials(program_id)` 返回各版的版本 ID、材料 ID、版本号、名称、上传文件 ID、内容哈希及状态。只能现场查验的版本可能没有本地文件 |
| 看数值与用量 | `values(session_id)` 返回回答绑定的值、单位、回答及运行 ID。`usage(session_id)` 返回调用数、已知费用小计及未知价格次数；存在未知价格时 `cost_usd` 为 `None` |
| 建立和提交 | `new_session(title)` 返回会话 ID。`submit(session_id, question, attachments=(), request_id=None)` 返回轮次。附件填当前会话可用的上传文件 ID |
| 等待与决定 | `turn(session_id, turn_id)` 查询；`await wait(session_id, turn_id, timeout=None)` 等至完成、中断、失败或需要决定。用 `decide_permission(session_id, request_id, grant=False)` 拒绝一次工具权限，用 `await decide_plan(session_id, turn_id, approve=False)` 拒绝待批计划 |
| 中断和继续 | `await cancel(session_id, turn_id)` 中断；`resume(session_id, turn_id, checked_calls=())` 继续。先逐项核对 `turn.resume_checks` 中无回执调用的实际结果，再传入已核对的 ID |
| 导出和找回 | `await export(session_id)` 创建研究包，返回 ID 和本地路径。用 `bundle(session_id, bundle_id)` 找回同一份包 |

表中方法均通过已打开的 `project` 调用。已归档会话可查询和找回既有导出包，也可用相同参数和原 `request_id` 找回既有轮次。读取错误可按 `SDKError.code` 处理，包括 `not_found`、`project_busy`、`closed`、`archived`、`conflict`、`invalid_request`、`timeout` 和 `operation_failed`。`wait` 超时后仍可用原 ID 查询。轮次执行失败的原因保存在 `turn.error`，例如项目分级不允许使用配置的模型时为 `policy_denied`。

## 从内部调用迁移

原先通过 `workspace.load` 和 `ResearchControls` 打开项目的脚本可改用上面的上下文管理器。原先自行遍历事件取数的代码可使用 `values`；文件选择用具体版本的 `file_id`。涉及真实研究的提交会使用项目的模型和工具，沿用其权限、分级和费用设置。

需要重试的脚本应在提交前调用 `new_request_id()`，把标识、会话 ID 和原始参数一起保存。重启后原样传给 `submit` 就能找回同一轮；相同标识对应不同问题或附件时返回 `conflict`。使用显式 `request_id` 时，若问题需要有损脱敏（包括 URL 片段），首次提交返回 `invalid_request`。可将公开的片段名称改写为正文，或省略该标识。旧标识遇到无法无损比较的输入时返回 `conflict`，避免把不同问题认作同一次重试。

已中断的轮次可显式调用 `resume`。恢复时若模型再次提出已执行的相同写入，日志会提示查阅原回执。当前 worker 被撤权时 SDK 返回 `policy_denied`。接口变更及弃用周期见 [ADR-061](adr/061-python-sdk.md)。
