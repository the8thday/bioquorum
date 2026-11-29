# ADR-054 · 受控的项目隔离环境装包（`install_packages`）

接受。自动安装的二进制来源、版本核对和环境认证条件由 [ADR-055](055-environment-and-sensitive-records.md) 补充。

## 背景

在真实生物医药分析中，Agent 经常需要使用默认依赖之外的科学计算包（例如 `scipy`、`biopython`、`scanpy`、`statsmodels`，或 R 的 `r-seurat`、`bioconductor-deseq2`）。按 ADR-017，kernel 运行在断网沙箱中，不能在代码里自行 `pip install` 或 `install.packages()`；过去只能由用户在终端手动执行 `pixi add`，对不懂代码的研究者门槛过高。

同时，装包机制必须同时回答两个实际问题：

1. **避免重复安装**：同一项目里已安装的包不应反复联网重装；跨项目也应复用本机包缓存，既省时又不占多余磁盘。
2. **项目删除时环境如何处理**：删除项目后不能在系统里留下难以清理的孤儿虚拟环境，恢复项目时原环境又要能照常重跑旧记录。

## 决定

1. **新增受控内置工具 `install_packages`（走 `tools.invoke()` 咽喉）**：
   - kernel 沙箱继续保持断网与只读环境目录，不放宽 ADR-017。
   - `permission = NETWORK`、`classification_floor = PUBLIC`、`output_trust = UNTRUSTED`、`target = "packages:<language>"`。
   - 严格校验包名：仅允许合法的 PEP 508 / conda 包名及简单版本约束（单次最多 20 个）；拒绝 URL（`http://`、`https://`、`git+`、`file://`、`@`）、本地路径与命令行选项注入（以 `-` 开头）。
   - 受现有分级、权限模式（`ask` 询问、`auto`/`full` 在 Public 项目放行）、项目显式撤销与审计日志统一管控。
2. **项目级隔离环境与不重复安装**：
   - **Python 默认项目（未启用 pixi）**：在项目目录内创建独立虚拟环境 `<project>/.bq-env/`（由 `uv venv` + `uv pip install` 管理，自动包含 `ipykernel`），并写出确定性锁文件 `<project>/.bq-env/requirements.lock`（SHA-256 记入 `env_lock_hash`）。
   - **R 包或已启用 pixi 的项目**：在项目目录内由 `pixi` 管理 `.pixi/envs/default/` 与 `pixi.lock`；若请求 R 包且尚未初始化 `pixi.toml`，自动写入包含 `conda-forge`/`bioconda`、`python`、`ipykernel`、`r-base`、`r-irkernel` 的最小配置后执行 `pixi add`。
   - **项目内查重**：安装前先按归一化包名（PEP 503 规则；R 包忽略 `r-`/`bioconductor-` 前缀）扫描当前目标环境已安装的包。已存在的包直接跳过；若全部已安装则零子进程、零网络、不重启 kernel 直接返回 `already_installed`。
   - **跨项目复用缓存**：底层 `uv` 与 `pixi` 使用本机全局只读下载缓存（硬链接/零拷贝），新项目装已缓存过的包几乎秒级完成，同时保持各项目环境与锁文件相互独立。
   - **安装后自动生效**：成功安装新包后，更新会话的 `env_lock_hash`，替换 `KernelManager` 工厂指向新的隔离解释器并关闭当前会话旧 kernel，后续 `python_execute` / `r_execute` 自动在带新包的隔离沙箱中启动。
   - **沙箱只读保护**：`.bq-env/` 与 `.pixi/` 挂载为沙箱只读目录，防止模型代码篡改已安装的依赖。
3. **环境生命周期跟随项目**：
   - 项目隔离环境位于项目目录内（`.bq-env/` 或 `.pixi/`）。
   - 删除工作台项目时（ADR-047），环境随整个项目目录原子移入 `~/.bioquorum/projects/.trash/<key>`；从回收站恢复项目时环境原样恢复，旧研究记录可照常重跑；彻底删除项目目录时环境一并清除，不残留孤儿环境。
   - 全局包下载缓存保留在系统缓存目录，不受单个项目删除影响。

## 后果

- Public 项目的 Agent 可以在不破坏断网沙箱与可复现锁文件的前提下，按需为当前项目安装缺失的 Python 或 R 科学计算包，安装完成后立即可用。
- 每次装包都经过 `tools.invoke()` 审计留痕，环境锁哈希随锁文件更新记入后续 `Run` 和研究包。
