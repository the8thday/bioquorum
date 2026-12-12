# v1.1 · 换一个过滤条件，原判断还成立吗？

打开[公开案例的离线比较表](../examples/v1.1/public.html)。这是一个独立 HTML 文件，双击即可阅读，无需启动工作台。基准和两项变体各占一行。点设置名称，展开 **Recorded code** 或 **Run evidence**，可以看到相应代码、命名值、输入哈希和环境。最后的 **Untested choices** 记录本次没有回答的问题。[同一记录的 JSON](../examples/v1.1/public.json)

如果参数在代码中被重新绑定，系统会拒绝这次替换。查看旧方案时，有歧义的比较仍计入计划分母。没有指定区分指标且主测量与新基准完全相同时，结果显示为 `uninformative`，以免把没有生效的参数变更误读为稳定。

## 在工作台回看

从仓库根目录打开本机已完成的验收项目。

```sh
uv run --no-sync bq workbench -C evals/results/v1_1/final/public
```

1. 在会话列表打开以 **Can this pooled QC selection supply** 开头的原始问题。打开 **Session actions → Method comparisons**。
2. 看 **Stricter detected-gene filter**。原值和重算基准均为 24,562。把最低检测基因数从 200 提高到 800 后剩余 3,331，低于下游抽样所需的 5,000。点 **3331** 查看这次运行和输入，再按 **Back to comparison** 返回。
3. 看 **Lower mitochondrial ceiling**。阈值由 10% 收紧到 5%，两个文库的线粒体 UMI 均为零，纳入集合没有变化。这一行记录为 **Cannot distinguish**。它提供的是过滤条件在这批数据上缺少区分力的证据。
4. 选 **Download offline report** 保存独立 HTML，或选 **Download comparison JSON** 交给脚本读取。回到原会话选 **Export research bundle** 可单独导出原分析。比较表里列出的子会话各自保留实际计算。

## 自己制定一次比较

在已审查的数值结论旁选 **Compare methods**。选择所绑定的命名值，展开原代码确认参数。填分析单位、基准方法、决策方向和阈值。每个变体填写参数名、基准值、替代值、改变理由。可选择另一项命名值检查参数是否真正改变了筛选集合。用嵌套过滤条件时，保留的对象数也可以提供依据；一般集合需要能识别成员变化的指标。

工作台支持每次改变一个显式数值设置。Python 可以选择唯一顶层赋值，或通过 `function.parameter` 指定本地函数唯一直接调用里的数值实参。R 使用开头参数区里的数值设置。严格大于或小于阈值时判定成立，等于时不成立。对本例的整数条形码数，`> 4999.5` 表示至少 5,000 个。

原数值缺少单位时，可按原代码补记研究者认定的单位及出处；原运行的单位字段仍可单独核对。填写记录者、尚未测试的选择和方案来源。根据历史运行补填时选 **Backfilled from an earlier analysis**。选 **Freeze comparison plan** 后核对预设，再选 **Run comparison**。要增加设置，可从同一结论另存新方案；已有结果仍可查。比较结果仅适用于列出的设置。原结论的可信度可在原会话查看。

## 在新目录复算

只复算预留夹具时，数据已随仓库提供。以下命令需要本机已具备可用的隔离内核，使用现有 Python 环境，全程无需模型账号。每次用新的输出目录。

```sh
uv run --no-sync python evals/v1_1_comparison.py --cases heldout --output evals/results/v1_1/my-check
uv run --no-sync bq workbench -C evals/results/v1_1/my-check/heldout
```

要复算公开案例，根据[输入清单](../examples/v09/data/geo-inputs.json)准备原始 GEO 文件。仓库已有清单，原始矩阵单独存放。本例只需要三个 GEO 输入和已有 Python 数值计算环境。[获取公开文件的示例](demo-v0.9.md)

```sh
uv run --no-sync python evals/v1_1_comparison.py --cases public --data examples/v09/data --output evals/results/v1_1/my-geo-check
```

每个案例目录产生 `source.json`、`comparison.html`、`comparison.json`、`score.json` 以及可重新打开的研究项目。原运行与变体均在真实 kernel 执行，回答生成使用固定脚本。[实测报告](release/v1.1-acceptance.md)
