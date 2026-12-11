# Branchcheck 外部 benchmark 选择记录

核对日期：2026-12-11。目标是找到可复现的并行 Coding Agent 任务，先检验提交后组合验证的发现时间、误报/漏报和成本，再检验 FreeHand 收到证据后的修复。现有合成分页案例仍是功能回归测试，不能代替外部证据。

| 候选 | 与本项目的贴合度 | 规模和运行门槛 | 本轮取舍 |
| --- | --- | --- | --- |
| [CooperBench](https://github.com/cooperbench/CooperBench) | 两个 Agent 分别实现功能，公开每个功能的描述、参考补丁和测试；最适合作外部双分支任务来源。论文发表于 ICLR 2026 workshop。 | 全集 652 对、12 个仓库、4 种语言；有 `flash_10`（10 对）、`flash`（50 对）和 `lite`（100 对）。正式 agent 运行依赖模型与容器后端；本机已可运行 Docker。 | **首选试跑任务源**。先筛 Python 且参考补丁可合并的对，再用真正的 Agent 产出独立分支；不能把参考补丁直接作为 Agent 结果。 |
| [AsynCodeBench](https://github.com/KaituoZhang/AsynCodeBench) | 显式生产者→消费者依赖和运行中的 Dependency Checker，与早发现问题高度贴近；有同步/异步协议对照。 | 19 个仓库级任务；官方要求 Linux x86_64、Docker、Python 3.12、uv 和模型端点，每个协议上限 100 次模型响应。 | 很好的方法与指标参照；完整五协议复现成本高，放在第二阶段。 |
| [SWE-bench Lite](https://www.swebench.com/lite) | 认可度更高，300 个真实 issue，另有 23 个开发实例；适合衡量基础 Coding Agent 能力。 | 原生为**单任务修复**，没有两名 Agent 的并行分支或跨分支合同；正式评测需容器。 | 不直接用作 Branchcheck 主结果。人为把两个 issue 配对会产生新的自建评测，不能称为原版 SWE-bench Lite 成绩。 |
| [NP-Bench / Nerveplane](https://arxiv.org/html/2610.07261) | 研究问题和事前规划、模糊提醒基线最接近。 | 公开论文与实验代码，但案例由作者手工构造；较新的预印本，外部认可度有限。 | 保留为**related work 与策略基线**，不把它单独充当广泛认可的测试集。 |

## CooperBench 数据核查

在独立目录 `D:\AI\cv\CooperBench-eval` 对官方仓库提交 `63b9d44d9f39a02fccf5bf0052db48a917a011fd` 做了浅克隆，读取 `dataset/subsets/flash_10.json` 与 `dataset/gold_conflict_report.json`。官方报告的 652 对参考补丁中有 499 对 Git 文本冲突，153 对能干净合并。`flash_10` 中 10 对有 7 对冲突、3 对干净合并；8 对属于 Python 仓库，其中 3 对干净合并：

| 任务 | 功能对 | 参考补丁的 Git 合并 |
| --- | --- | --- |
| `pallets_jinja_task/task1559` | `4+8` | 干净 |
| `pallets_jinja_task/task1621` | `4+5` | 干净 |
| `huggingface_datasets_task/task6252` | `4+6` | 干净 |

这仅是**元数据筛选**，尚未执行测试，也未证明上述三对“各自通过、合并后失败”。官方数据说明每个功能的参考补丁在基线上通过自己的测试，整份 `combined.patch` 通过全部测试；它同时明确不同功能的参考补丁原本不保证可直接合并。特别是 `combined.patch` 已经包含人工解决后的答案，不能用作 Branchcheck 的待诊断输入。参考：[数据说明](https://github.com/cooperbench/CooperBench/blob/main/dataset/README.md)、[冲突报告](https://github.com/cooperbench/CooperBench/blob/main/dataset/gold_conflict_report.json)、[10 对子集](https://github.com/cooperbench/CooperBench/blob/main/dataset/subsets/flash_10.json)。

## 最小试跑与判定

1. 启动本机 Docker 后，先用官方 harness 的单任务/功能对参数验证环境和测试 oracle；固定仓库版本、模型、预算与测试镜像。若暂时不用容器，可先下载任务说明和补丁做静态筛选，但不能把它报告为正式 benchmark 运行。
2. 先选上述 3 对 Python 任务，每对从共同基线让两个 FreeHand worker 各自实现一个功能。保存各自提交、事件时间线和测试输出。不要给模型参考实现或隐藏测试。
3. 按相同任务与预算比较最终统一验证、每个检查点全对验证、Branchcheck 选择性早检。加一组只给模糊提醒的反馈条件；模型修复实验另测“具体失败证据”对照。保留最终合并门禁。
4. 单独统计：文本合并冲突、可合并但两套测试有失败、两套测试通过、环境错误。只有第二类且两侧分别通过时才是目标集成回归。若三对都没有目标回归，应扩到 `flash` 中经相同规则筛选的 Python 对，或把它们仅作为负例；不能把未触发写成成功修复。
5. 报告从第二个不兼容提交到报警、反馈送达、下一次相关编辑的时间差，原始/最终成功率、实际执行的快照数与测试秒数。用至少数次独立运行观察波动，逐例保留可复现命令和固定提交哈希。

## 本机小规模执行（2026-12-11）

Docker Desktop 已由用户迁到 `D:\Docker\DockerDesktopWSL`。Docker Hub 拉取超时，因此本轮**没有使用官方任务镜像或官方 harness**。`scripts/cooperbench_probe.py` 复用本机已有的 CUDA 镜像，在一个自动回收的容器里安装 Python/pytest，将任务仓库、参考补丁工作副本和报告放在 D 盘。它先断开容器网络，再运行同一测试文件的基线、A、B、合并后 A 测试、合并后 B 测试。该脚本是 **oracle 冒烟探测**，不是 Agent benchmark 成绩，也没有接入 Branchcheck 的实时调度。

| 外部任务 | 基线 | A | B | 合并测 A | 合并测 B | 判断 |
| --- | --- | --- | --- | --- | --- | --- |
| Jinja `task1559`，功能 4+8 | 通过 | 通过 | 通过 | 通过 | 通过 | 未观察到回归；本机报告 `D:\AI\cv\CooperBench-eval\reports\task1559-e761fd20.json` |
| Jinja `task1621`，功能 4+5 | 通过 | 通过 | 通过 | 通过 | 通过 | 未观察到回归；本机报告 `D:\AI\cv\CooperBench-eval\reports\task1621-20857878.json` |

第二对首次试跑使用 pytest 7.4，旧版 Jinja 的 nose 风格测试在收集阶段触发兼容性错误；改用 pytest 6.2.5 后五项通过。Docker 数据迁移中断过一次自动运行，记录为环境错误，不计入测试失败。自动重跑后 `docker system df` 显示仅原有 3.317 GB CUDA 镜像，容器、卷和构建缓存均为 0。脚本仅保留 D 盘的 Git 工作副本和小型 JSON 报告，并在已有试跑目录达到上限时拒绝继续创建。递归清理旧目录被自动审批拦截，未执行。

复现第一对（先把 Jinja 仓库 checkout 到 `setup.sh` 指定的 base commit）：

```powershell
python scripts/cooperbench_probe.py --source D:\AI\cv\CooperBench-eval\jinja-source --dataset D:\AI\cv\CooperBench-eval --output D:\AI\cv\CooperBench-eval --task-id 1559 --features 4 8 --test-target tests/test_ext.py
```

下一步不能拿这两组全绿的参考补丁声称提前报警收益。先从 CooperBench 的真实 Agent 轨迹寻找“单独合格、干净合并后失败”的案例，或由 FreeHand 在这两组任务上独立生成候选提交；然后固定这些提交，对最终统一验证、全对早检和 Branchcheck 选择性早检做同轨迹回放。需要把任务环境与测试版本固定，分开报告文本冲突、功能失败、环境错误和反馈时机。
