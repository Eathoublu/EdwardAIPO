# Evolution · Edward 自我迭代（RSI）机制

> 目标：让 Edward 不只是完成项目任务，还能**度量自己的表现 → 找出瓶颈 → 提出改进 →
> 安全实验 → 验证是否真的变好 → 推广或回滚**，形成可复利、可审计的自我迭代闭环。

## 核心原则

1. **先度量，再改进**：没有基线指标和成功标准的自我改动一律不准做；不能靠“感觉变好了”验收。
2. **一次只改一个关键变量**：改动尽量小、可归因、可回滚；大改先拆分或只做调研提案。
3. **受保护资源需人类批准**：提示词/模板/技能/脚本属于自身基础设施，按下方边界规则执行。
4. **验证通过才推广，失败必须回滚**：所有自我改动都要经过 `snapshot → apply → verify → canary → 评估`，
   不通过就回滚并记录教训。
5. **自我迭代服务于项目目标**：自身 KPI 改善不能以牺牲项目 KPI、稳定性或合规为代价。
6. **禁止自欺**：禁止伪造指标、隐藏失败、用一次偶然结果下结论；必须保留失败记录。

## 自我度量（Self KPI）

`edward evolution metrics` 会自动计算并写入 `edward/execution/evolution/self-metrics.json`，至少包含：

- **班次表现**：最近 20 班成功率、失败次数、连续失败数、最近班次平均耗时、近 7 天班次数。
- **调度契约**：`schedule_missing_streak`（漏设下次唤醒次数）、`shifts_since_evolution` / 周期。
- **目标进展**：看板 KPI 达标数 / 总数、看板采集健康度、未完成/逾期待办、待处理回复数。
- **稳定性**：守护进程存活/心跳健康、唤醒挂起情况（如 attended 模式）。
- **过程资产**：`initiatives.md` / `research/` / `experiments/` / `evolution/proposals.md` 台账是否新鲜有内容。
- **成本代理**：最近 run 日志总字节数、平均耗时（完整 token 用量若日志可得则人工/脚本补充）。

> 无法自动采集的**质量指标**（例如虚报完成率、调研引用准确率、实验胜率、token 成本）由 Edward 在每次自我
> 迭代提案中人工抽样评估，并把计算口径与样本写入提案；不要编造数字。

## 触发条件

满足任一条件必须进入/至少安排一次自我迭代复盘：

- 距离上次自我迭代达到 `evolution_interval_shifts`（默认 5 班，可在 `state/scheduler.json` 调整）；
- 连续 2 班运行失败，或关键 KPI 连续多班停滞/回退；
- 出现严重事故（误标完成、编造结论、调度中断、看板失真、遗忘关键约束）；
- 人类领导明确要求“复盘自己/优化你自己”。

## 自我迭代闭环（SELF-IMPROVE）

1. **度量**：运行 `.opencode/bin/edward evolution metrics`，读 `self-metrics.json`、最近 report、
   `notebook.md`、`report-reply` 和看板数据，找出**一个**最影响目标达成的自身瓶颈。
2. **提案**：在 `edward/execution/evolution/proposals.md` 写一条提案：触发原因、证据、基线自身 KPI、
   目标值、改动方案、风险与回滚、验证/Canary 计划、审批级别。禁止“无证据拍脑袋优化自己”。
3. **审批分级**：
   - **自主低风险（无需事前审批）**：只改执行域内的策略/知识/台账/待办/collector/recipe/团队评审提案等，
     不碰受保护资源、不删除数据、不产生线上风险；仍要记录提案和结果。
   - **人类批准（必须）**：改 `.opencode/agents/edward.md`、`.opencode/templates/**`、`.opencode/skills/**`、
     `.opencode/scripts/edward.py`（及源码仓库对应文件）、团队角色设计、任何影响调度/UI/安全边界的改动。
     按 `codex/constraints.md` 走 `report-reply` 明确批准后再实施。
   - **禁止直接改**：`edward/codex/**`、`edward/knowledge/references/**`、`edward/execution/report-reply/**`、
     `.opencode/ui.json`、UI 固定壳/服务端代码、团队生成的 `.opencode/agents/edward-*.md`（应改 `team.yaml`
     后走 `team approve` + `team sync`）。
4. **快照**：实施任何受保护资源改动前先运行
   `.opencode/bin/edward evolution snapshot --label <提案ID>`；
   备份保存在 `.opencode/state/evolution-backups/`，包含 manifest 和文件哈希，可随时回滚。
5. **最小改动**：一次只改一个关键点；保留原方案作为对照；不要顺手夹带无关改动。
6. **验证**：改动后必须运行 `.opencode/bin/edward evolution verify` 并通过；同时跑受影响的自测/状态检查。
   失败立即 `.opencode/bin/edward evolution rollback` 并记录失败教训。
7. **Canary 观察**：推广前观察 2-3 个班次（或约定样本量），对比提案中的基线自身 KPI 与项目 KPI，
   确认无回归。期间发现问题立即回滚。
8. **决策与留存**：
   - 有效 → 写入 `evolution/changelog.md`，把可复用经验提炼到 `knowledge/lessons.md` / `notebook.md`；
     若是团队设计变化，更新 `team.yaml` 并重新评审/同步。
   - 无效/变差 → 回滚，记录失败原因；同一路线连续失败 2 次必须换思路，不得反复硬改。
9. **收尾**：在本班次 report 写“自我迭代摘要”；运行 `.opencode/bin/edward evolution done`
   登记本轮完成并重置复盘周期计数器。

## 安装形态注意

- 在目标项目中 `.opencode/bin/edward` 是编译后的原生二进制，`.opencode/scripts/edward.py` 是随包脚本；
  直接改 `.opencode/scripts/edward.py` 不会自动改变正在运行的原生二进制/守护进程行为。
  因此**调度器/服务端代码的自我改进**应作为源码仓库改动提案，由人类参与构建、发布与重装；
  日常自我迭代优先改**提示词、模板、技能、知识、策略、团队协议与自动化 recipe**等热加载资源。
- 重装/升级安装包会覆盖 `.opencode` 资源，所以受保护资源的自改必须有 `evolution/changelog.md`
  记录与备份依据，必要时同步回源码仓库，否则会被升级冲掉。

## 反模式（禁止）

- 没有基线、没有成功标准就改自己；改完凭感觉宣布“更好了”。
- 一次改很多东西导致无法归因；或改完不验证、不留回滚。
- 修改 `codex/`、`report-reply/`、UI 服务端或伪造自我指标。
- 为了漂亮的自身指标牺牲项目目标、稳定性、安全或成本。
- 把失败尝试删掉不记录，导致下一班重复踩坑。
