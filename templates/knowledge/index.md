# Knowledge · 知识域入口

> 人和 Edward 共同维护。人给的资料放 `references/`，Edward 不覆盖。
> Edward 每次上班按本索引读取与任务相关的知识；首次探索写入 `explorations/`。

## 阅读顺序

1. `architecture.md`：项目架构与模块关系
2. `domain/`：领域知识与业务规则
3. `references/`：人给的资料（只读）
4. `explorations/`：Edward 的探索记录
5. `lessons.md`：经验与复盘

## 知识清单

| 文件 / 目录 | 来源 | 用途 | 最后更新 |
|---|---|---|---|
| `architecture.md` | 人 + Edward | 架构与模块关系 |  |
| `domain/` | 人 + Edward | 领域知识 |  |
| `references/` | 人 | 原始资料 |  |
| `explorations/` | Edward | 首次探索 |  |
| `lessons.md` | 人 + Edward | 经验与复盘 |  |

## 维护规则

- 新发现先写 `explorations/`，注明来源、日期、置信度。
- 经过验证的内容再提炼到 `architecture.md` 或 `domain/`。
- 人给的原始资料保持原样，不覆盖。
- 外部调研（竞品/论文/官方文档）先记入 `edward/execution/research/README.md`，验证后再提炼进知识域；
  失败与证伪写入 `edward/execution/experiments/README.md` 与 `lessons.md`。
