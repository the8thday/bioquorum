# ADR-053 · 会话归档与恢复（不做单条会话物理删除）

接受。

## 背景

在日常使用与测试工作台时，研究者经常需要清理不再关注的试探性会话。此前系统虽然已支持 `session_archived`（v0.7.1），但在工作台存在两处体验缺口：

1. 侧栏会话列表每行只提供改名按钮，归档入口藏在打开会话后的右上角 `⋯` 菜单内，无法从侧栏直接收起任意会话。
2. 归档是单行道：归档后会话从工作台彻底消失，界面既不能折叠浏览已归档会话，也无法恢复（取消归档）。

另一方面，单条会话不应提供物理删除：事件日志是只追加的唯一写入路径（ADR-002）；会话可能被其他会话分叉引用（`session_forked`）、被研究线结论或决定引用，并承载真实的模型费用账本（`ModelCall`）与权限审计记录。若需彻底清除临时测试数据，应以项目为单位移入回收站（ADR-047）。

## 决定

1. **单条会话只归档、不物理删除**：保持事件日志不可变，确保分叉血缘、研究线溯源、审计日志与费用账本完整。
2. **新增 `session_unarchived` 事件**：归档完全可逆。
   - `storage/projections/handlers.py` 消费 `session_unarchived` 将会话投影状态恢复为 `active`。
   - `application/controls.py` 按事件流中最近一条 `session_archived` / `session_unarchived` 判定归档状态（不再用历史中是否出现过 `session_archived`），并提供幂等的 `unarchive(sid)` 与 `archived_sessions(query="")`。
   - `application/record.py` 的快照返回 `archived: bool`。
3. **服务端与工作台交互**：
   - `GET /api/sessions` 保持 `sessions` 为活动会话列表不变，新增 `archived_sessions` 返回已归档会话（同样支持 `?q=` 搜索）。
   - 新增 `POST /api/sessions/{sid}/unarchive` 恢复已归档会话。
   - 侧栏 `Sessions` 列表每行右侧提供统一的 `⋮`（三点）操作菜单（悬停/聚焦显示），收纳 `Rename`、`Copy link` 与 `Archive`，不挤占标题宽度且便于后续扩展；归档非当前会话时留在当前视图并刷新列表。
   - 侧栏底部提供默认折叠的 `Archived (N)` 分组，展开后可点击只读查看完整研究记录与证据，并通过同一风格的 `⋮` 菜单一键 `Restore` 恢复回活动列表；打开已归档会话时顶部展示归档横幅与恢复按钮，并隐藏提问输入框。

## 后果

- 研究者可以像清理普通聊天列表一样在侧栏随手收起废会话，同时零风险误删：随时可展开 `Archived` 查看证据或一键恢复。
- 不破坏事件不可变性、研究线依赖或费用/审计完整性。
