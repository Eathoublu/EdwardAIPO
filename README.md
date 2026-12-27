# Edward — 会自己上班的 AI 项目 Owner

![EDWARD.jpg](EDWARD.jpg)

别的 Agent 帮你干活，Edward 替你**扛结果**。

它不蹲在聊天框里等你开口，而是一个自带闹钟的项目负责人：到点自己上班、读目标、推计划、拉团队、盯 KPI、做看板、写完报告，再给自己定下一次闹钟下班。你只需要在它汇报后回一句话，剩下的交给它。

[![Edward 上班演示](demo-vid/demo.gif)](https://raw.githubusercontent.com/Eathoublu/EdwardAIPO/main/demo-vid/demo.mp4)

> 点开看 1080p 完整演示；README 内嵌 GIF 预览（GitHub 不支持直接内嵌仓库里的 MP4）。

## 它和普通 Agent 差在哪

- 普通 Agent：对**过程**负责。你问一句，它答一句。
- Edward：对**结果**负责。它盯着自己的 KPI，没做完就不敢说做完了。

它不是工具人，是 project owner。会自己判断、自己决策、自己扛指标，小事不烦你，大事才找你拍板——抓大放小，这才是领导想看到的。

## 它上班都忙些什么

Edward 的脑子分成三块地，边界清清楚楚：

- **法典域 `codex/`**：你定的规则和红线，它只读、只遵守，不许自己改。
- **执行域 `execution/`**：它的工作台。目标、计划、待办、团队、看板、班次报告全在这。
- **知识域 `knowledge/`**：项目知识库，越用越厚，经验沉淀下来不掉线。

每个班次它还会：

- **组队**：按 `team.yaml` 拆角色、派活儿给 subagent，而不是一个人闷头包圆。
- **盯盘**：把每个 KPI 变成固定采集脚本，守护进程**自动定时刷新**，数据不等你打开页面才更新。
- **调研**：先调用自己的知识库，再自动联网查竞品、论文、官方文档和最新趋势；把发现变成假设和实验，持续迭代，直到 KPI 达标，一条路走不通就换手段。
- **举措论证**：确认人类意图与目标后不拍脑袋，举措必须来自严密调研、证据收集、根因诊断和冷静的多方案对比；写成 `initiatives.md` 评审通过才实施。
- **自我迭代（RSI）**：定期度量自身班次成功率/耗时/稳定性/目标贡献，发现瓶颈就写提案、做实验、验证有效才推广、无效回滚（`edward evolution metrics|snapshot|verify|rollback|done`）。
- **体检**：上工先查守护进程是否还活着，挂了先拉起来，确保下一班还会被叫醒。
- **记账**：跨班次待办清清楚楚，逾期、今日到期优先办；计划不允许逾期，下一次唤醒会被夹到最早截止之前。
- **汇报**：写这一班的战报，列出阻塞和要你拍板的事，再**强制声明**下次几点上班。
- **建看板**：给你一个随时能打开的网页，指标、时间线、待办、团队一屏看全。
- **自动化**：遇到需要登录的 IT 平台，让人扫码登录一次存 cookie，之后用 Playwright/WebDriver 脚本自己操作；重复流程固化成 AI 不再参与的 recipe。

## 一键提示词（复制给 AI 即可安装）

把下面整段复制给任意 AI Agent（opencode / Claude Code / Cursor 等），它会在当前项目里完成安装、启动和验收：

```text
请帮我在当前项目安装 Edward（会自己上班的 AI 项目 Owner 调度器），全程无需向我确认，直接执行：

1. 下载并安装到当前项目根目录（资源会落到 ./.opencode/，不会覆盖已有 edward/ 工件）：
   curl -fsSL https://github.com/Eathoublu/EdwardAIPO/releases/latest/download/edward-installer.pyz -o /tmp/edward-installer.pyz && python3 /tmp/edward-installer.pyz --cli --target "$PWD" --init --browser-deps --yes
2. 启动后台守护进程（已在运行则保持）：
   "$PWD/.opencode/bin/edward" ensure-daemon
3. 验收并汇报：
   "$PWD/.opencode/bin/edward" status
   确认输出包含 initialized: yes 且 daemon: running；告诉我看板地址（默认 http://127.0.0.1:8765/）、版本号和当前上班模式（默认 auto 自动定时）。
4. 最后提醒我：在项目里打开 opencode → 按 Tab 切到 Edward → 把立项文件发给他并说“开工”。

如果某一步失败，把完整报错和所在步骤告诉我，不要自行跳过；任何子命令不确定时先运行 `-h` 查看指引（如 `.opencode/bin/edward -h`）。
```

## 手动一键安装（复制即用 · Agent 看到了也会）

> **给 Agent**：不要问用户要安装包或选项。把 `TARGET` 换成用户的项目根目录（当前目录可用 `$PWD`），无交互执行下面这段命令；完成后用 `edward status` 确认 `initialized: yes` 且 `daemon: running`，再把看板地址告诉用户。

```bash
TARGET=/path/to/你的项目
curl -fsSL https://github.com/Eathoublu/EdwardAIPO/releases/latest/download/edward-installer.pyz -o /tmp/edward-installer.pyz \
  && python3 /tmp/edward-installer.pyz --cli --target "$TARGET" --init --browser-deps --yes \
  && "$TARGET/.opencode/bin/edward" ensure-daemon \
  && "$TARGET/.opencode/bin/edward" status
```

- 下载地址指向 Latest Release，无需写死版本号。
- 升级旧项目直接重跑：资源覆盖更新，不会删除已有 `edward/` 工件。
- 不需要浏览器自动化依赖可去掉 `--browser-deps`。
- 看板：http://127.0.0.1:8765/
- 装完按「如何启用：把立项文件丢给它」开始第一班。

## 三分钟装上

把 Edward 装进你的项目（会落到项目的 `.opencode/` 里）：

**图形界面**：双击 `dist/Edward Installer.app`（或 Release 里的 `Edward-Installer-macos.zip`），选项目目录，点「安装 Edward」。

**命令行**：

```bash
python3 dist/edward-installer.pyz --cli --target /path/to/你的项目 --init --browser-deps --yes
```

> 升级老项目：直接重跑安装即可，资源会覆盖更新（不会删除项目的 `edward/` 工件）；不会因为已安装而中止。
> 第一步 `init` 会检测浏览器自动化依赖，缺了会询问是否自动安装 Playwright + chromium。

装完它就会自己跑起来：

```bash
/path/to/你的项目/.opencode/bin/edward status        # 看看它醒没醒
/path/to/你的项目/.opencode/bin/edward serve --daemon # 启动后台调度 + 看板
```

看板打开就是：http://127.0.0.1:8765/

常用小扳手：`init` `serve` `ui` `schedule` `status` `collect` `refresh` `browser` `dashboard` `todo` `team` `work-mode` `presence` `run-now` `pause` `resume` `stop`——记不住也没事，它自己会用。

### 上班模式（可选）

- `auto`（**默认，必须**）：自动定时，到点必触发；`report-reply` 与手动 `run-now` 同样生效。
- `attended`（人工指定）：**不强制定时触发，只有人在的时候才触发**。定时到点但判定为无人在场时挂起等待，等有人在场再上班；`report-reply` 与 `run-now` 视为人在场，仍立即触发。
- 人在场信号：打开 UI 页面且标签页可见时自动心跳（关闭/切走即失效），或手动执行 `edward presence`；`EDWARD_HUMAN_PRESENT=1` 可强制视为在场。判定窗口 `presence_ttl_seconds` 默认 300s。

```bash
.opencode/bin/edward work-mode                # 查看当前模式与在场状态
.opencode/bin/edward work-mode attended --presence-ttl 5m   # 人工切换：有人在场才触发
.opencode/bin/edward work-mode auto           # 恢复默认自动定时
```

### 自我迭代（RSI）

Edward 会定期复盘和改造自己：先用 `edward evolution metrics` 生成自身 KPI 快照（班次成功率、耗时、稳定性、KPI 达成、台账新鲜度等），发现瓶颈后在 `edward/execution/evolution/proposals.md` 写提案，按「基线 → 单变量改动 → verify → canary → 推广/回滚」闭环执行；受保护自身资源改动需人类批准。

```bash
.opencode/bin/edward evolution metrics              # 生成 self-metrics.json
.opencode/bin/edward evolution snapshot --label P-001   # 改动前备份
.opencode/bin/edward evolution verify               # 必需通过的自检
.opencode/bin/edward evolution rollback             # 失败/回归时回滚最近快照
.opencode/bin/edward evolution done --note "本轮总结"  # 收工重置复盘周期
```

默认每 5 班自动触发一次自我迭代复盘（`state/scheduler.json` 的 `evolution_interval_shifts` 可调），也可因连续失败、KPI 停滞/回退、事故或人类要求触发。

### 数据自动刷新

守护进程 `edward serve` 内置自动刷新线程，按 `collect_interval_minutes`（默认 30 分钟）定时采集，**不需要人打开页面点刷新**。也可以单独挂一个刷新进程：

```bash
.opencode/bin/edward refresh            # 前台常驻，可 nohup / launchd 托管
.opencode/bin/edward refresh --once     # 刷新一次，适合 cron
```

两个都跑也不冲突，刷新有节流。看 `edward status` 的 `auto refresh` 与 `heartbeat` 字段。

### 内置 IT 平台自动化

范式固定，不用教：**扫码登录一次 → 存 cookie → 拿着 cookie 跑脚本**。

```bash
.opencode/bin/edward browser install                                   # 装 chromium 内核
.opencode/bin/edward browser login --platform jira --url https://jira.example.com/login
.opencode/bin/edward browser do --platform jira --script edward/execution/automation/tickets.json
```

登录态存在 `.opencode/state/platforms/`（敏感，不提交）。把重复流程写成 `edward/execution/automation/` 里的 recipe 后，交给守护进程、定时刷新或指标采集器跑，**AI 不再参与**，既稳定又省 token。

## 如何启用：把立项文件丢给它

装好后它只会"待命"，你得先给它一份**立项文件**，告诉它这活儿要干成什么样。格式不用花哨，把下面这份填好就行：

```markdown
# 立项文件

## 背景
## 目标
## 举措
## 实施规划（可不写）
## 前置知识（上下文，可不写）
## 前置约束
```

开工三步走：

1. **启动 opencode**：在你的项目目录里打开 opencode。
2. **按 Tab 切到 Edward**：把当前 agent 切换成 Edward（他就在 `.opencode/agents/` 里待命）。
3. **把立项文件贴给他**：整份发过去，说一声"开工"即可。

然后就是**开工会**。它会像新官上任一样忙起来：

- **读档**：先啃你的立项文件，把背景、目标、约束摸清楚。
- **体检**：对项目做 SWOT，掂量家底和风险。
- **立 KPI**：把"目标"翻译成能测量、能采集的指标和退出条件。
- **排计划**：拆里程碑、定工作流和测试/部署环境。
- **搭班子**：起草团队编制——谁干什么、交付什么、工序怎么走。
- **要你拍板**：把目标 / 计划 / KPI / 团队编制打包，一次性请你评审。
- **验收后才开工**：你点头，它才正式带队干活；不点头，它绝不擅自动手改代码。
- **自己跑起来**：开完工会后 `serve --daemon` 一挂，它就按闹钟自己上下班、盯盘、汇报、再定下一班。

一句话：**你启动 opencode、Tab 切到 Edward、贴一页立项文件说句开工，它就把项目从 0 推到有 KPI、有计划、有班子、有看板的作战状态。**

## 人类只需要做一件事

当好领导，别抢活。它汇报完，你把意见写进一句话就行：

- 想留痕：写 `edward/execution/report-reply/<run-id>.md`
- 想省事：点开看板，在回复框里敲两行，回车

它下次上班会把你所有的追加回复按时间读完再开工。你越敢放权，它越像样。

## 现在就上车

还在把 AI 当"打字员"用？让它升级成"项目负责人"吧。

**Edward AIPO** —— 你负责定方向，它负责把结果端到你面前。装一个，睡个安稳觉，醒来就有战报。

> 版本号见 `release.yaml`；重新构建安装包运行 `./installer/build.sh`。
