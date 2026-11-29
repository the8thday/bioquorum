# v1.2 · 回看一条被更正的机构测量

需要从科研机构读取记录时，可在项目中单独配置数据库、LIMS 或 ELN，按需选择其中一种或多种。本例为了演示跨来源核对，启用了全部三种。

在本例中，两个样本的显示名称都是 `Tube A`。内部数据库的样本号把 `S-001` 对应到 LIMS 测量 `M-001` 和 ELN 笔记 `NOTE-001`。研究者根据初版的 8 ng/mL 决定复测低于 10 ng/mL 的样本。查看[合成研究包](../examples/v1.2/program.zip)内的 `handoff.json` 可以找到这项决定当时引用的结论版本。[本次实跑结果](../examples/v1.2/acceptance.json)

## 从空项目重跑

从仓库根目录运行以下命令。第一条需要本机已可用的隔离 Python kernel，使用打包的三个离线来源和脚本化研究对话，全程无需账号。输出目录须为空或尚未创建。结果写入该目录的 `acceptance.json`，其中的 `bundle_path` 相对于该项目。

```sh
uv run --no-sync python evals/v1_2_institutional.py --project evals/results/v1_2/my-study
uv run --no-sync bq workbench -C evals/results/v1_2/my-study
```

1. 打开 **Materials**，选择 **Review concentrations after a source correction**。研究线内共有六份材料版本。数据库和 ELN 的来源项目均为 `STUDY-01`。
2. 打开 **Browse institutional sources**，选择 `labdb`，输入来源项目号 `STUDY-01`。留空样本号可查到同名的 `S-001` 和 `S-002`。输入 `S-001` 后可分别从三个来源选择其记录。查询报告会显示已读页数以及读取是否完整。
3. 在 `M-001` 的历史中查看 `r1`、`r2` 和 `r3`。下载前两版获准留存的 CSV，比较浓度 8、12 和质控状态 `preliminary`、`verified`。第三版记录源端撤回。按材料查看下游运行和结论，交接记录中可以核对待复核项和原决定。
4. 查看 `M-002` 的独立计算，仍为 5 ng/mL。打开 `NOTE-001` 查看来源修订与现场核验说明。它的引用可随研究线交接，正文留在来源端。
5. 进入 **Project settings → Permissions**，可取消 `connector · institution:lims` 并保存。回到已打开的结果再导入，或重新查询，均会遇到拒绝；已获准保留的历史材料仍可追溯。再次勾选并保存可恢复本项目的读取权限。

若要从工作台逐次导入，可在同一离线项目内新建研究线，先导入 `M-001/r1`，再用 **Review source revisions** 依次选择 `r2` 和 `r3`。创建新研究线后可以查看每一步的历史。[离线配置](../examples/v1.2/bioquorum.toml) · [只读网关契约](research/v1.2-institutional-gateway.md) · [验收范围](release/v1.2-acceptance.md)
