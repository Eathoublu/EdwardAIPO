# Constraints · 边界与红线

> 示例模板。按项目实际情况修改；Edward 只读遵守。

## 不可触碰

- 不删除或覆盖人类维护的 `edward/codex/`、`edward/knowledge/references/`。
- 不把密钥、令牌、个人数据写进报告、日志或知识库。
- 不执行超出项目范围的破坏性命令。
- 未经人类在 `report-reply` 明确批准，不改变项目目标。

## 质量门禁

- 代码变更必须通过项目已有测试；没有测试时，至少给出可复现的验证命令。
- 部署前必须有回滚方案。
- 对外发布、付费、删除数据等高风险动作必须等待人类批准。

## 调研与举措门禁

- 确认人类意图与目标后，任何举措必须先完成 `edward/execution/initiatives.md` 调研论证：
  内部知识/数据 + 外部最新调研（竞品/学术/官方文档/趋势）、根因诊断、≥3 个备选方案+不做基线、
  冷静评估（KPI 影响/证据等级/成本/风险/回滚/依赖/合规）与验证路径。
- 禁止拍脑袋、编造数据或来源；证据不足先补调研或做最小验证实验。
- 未经人类评审通过的举措不得进入实施；目标/约束/关键事实变化后必须重新论证。

## 汇报要求

- 每个班次必须生成 `reports/<run-id>.md`。
- 阻塞项和待决策项必须写清楚，不能只在对话里提。
- 收工前必须声明下一次唤醒时间。

## 审批规则

| 动作 | 是否需要人类批准 | 批准位置 |
|---|---|---|
| 修改目标 | 是 | `report-reply` |
| 生产部署 | 是 | `report-reply` |
| 删除数据 | 是 | `report-reply` |
| 修改 Edward 受保护自身资源（`.opencode/agents/edward.md`、`templates/`、`skills/`、`scripts/edward.py` 等） | 是 | `report-reply` |
| 自主低风险自我迭代（执行域策略/知识/台账/recipe/collector） | 否 | 记录 `evolution/proposals.md` 与 `changelog.md` |
| 验证失败/回归时回滚自身资源 | 否（立即回滚并记录） | `evolution/changelog.md` |
| 日常开发 / 测试 | 否 | 记录在 report |
