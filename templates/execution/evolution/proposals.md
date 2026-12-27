# Evolution Proposals · 自我迭代提案台账

> 每次自我改进先在这里登记，再用数据验证；没有基线和成功标准不准实施。
> 受保护资源改动必须附人类批准依据并先做 snapshot；详见 `README.md`。

## 提案台账

| ID | 日期 | 触发（周期/失败/停滞/事故/人类要求） | 观察与证据 | 目标自身 KPI（基线 → 目标） | 改动方案（单变量） | 范围 / 审批级别（自主低风险 / 人类批准） | 风险与回滚 | 验证 / Canary 计划 | 状态 | 结果与结论 |
|---|---|---|---|---|---|---|---|---|---|---|
|  |  |  |  |  |  |  |  |  | draft / awaiting-approval / approved / canary / promoted / rolled-back / rejected |  |

## 状态说明

- `draft`：已发现问题，尚未形成完整提案
- `awaiting-approval`：提案已写清，等待人类在 `report-reply` 批准（受保护资源改动必经）
- `approved`：已获批准，可 snapshot 后实施
- `canary`：已实施，正在观察 2-3 个班次
- `promoted`：验证有效，已写入 `changelog.md` 并推广
- `rolled-back`：无效/回归，已回滚并记录原因
- `rejected`：提案被否决或主动放弃

## 单条提案详情（重大改动使用）

### 提案 <ID> · <标题>

- **触发与背景**：
- **证据 / 数据口径 / 样本量**：
- **基线与目标自身 KPI**：
- **根因判断**：
- **改动方案（只改一个关键变量）**：
- **影响范围（文件 / 资源 / 流程）**：
- **审批级别与依据**：自主低风险 / 人类批准（`report-reply/<run-id>.md`）
- **风险、反证条件与止损线**：
- **回滚方案（快照 ID）**：
- **验证命令 / Canary 班次数**：
- **结果（指标对比）与结论**：
- **沉淀去向**（`knowledge/lessons.md` / `notebook.md` / `changelog.md` / `team.yaml` 等）：
