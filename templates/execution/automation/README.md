# Automation · AI 不再参与的可复用脚本

这里是 Edward 把「一次性探索」固化成「可重复执行」的地方。

## 为什么

AI 很贵，也很慢。任何**重复发生**的 IT 平台操作，都不应该每个班次再让 AI 现场想一遍。
做法是：第一次由 Edward 探索出一条可行路径 → 固化成 recipe 脚本 → 以后由守护进程 / cron /
采集器直接跑脚本，AI 只负责在脚本坏掉时修脚本。

## 三步范式

1. **登录一次，存 cookie**

   ```bash
   .opencode/bin/edward browser login --platform <平台id> --url <登录页>
   ```

   浏览器会弹出来，人扫码 / 输账号登录。登录态落在
   `.opencode/state/platforms/<平台id>.storage.json` 和 `.cookies.json`。
   这些文件含敏感凭证，**不要提交到仓库**。

2. **把操作写成 recipe**

   参考 `example_recipe.json`，把步骤固化为 JSON：

   ```json
   {
     "platform": "grafana",
     "engine": "playwright",
     "headless": true,
     "timeout_seconds": 60,
     "steps": [
       {"action": "goto", "url": "https://grafana.example.com/d/abc"},
       {"action": "wait_for", "selector": "#panel-1"},
       {"action": "extract_number", "selector": "#panel-1 .value", "save_as": "mrr"}
     ]
   }
   ```

3. **以后只跑脚本，不再叫 AI**

   ```bash
   .opencode/bin/edward browser do --platform grafana \
     --script edward/execution/automation/mrr.json --value-var mrr
   ```

   也可以直接把它当成一个指标采集器：在 `dashboard/metrics.json` 里用
   `command_metric.py` 包一层，`METRIC_COMMAND` 指向上面这条命令即可，
   这样自动刷新进程会定时把数字刷进看板，全程没有 AI。

## 支持的动作

`goto` `wait_for` `click` `fill` `press` `select` `set_input_files` `wait`
`extract_text` `extract_number` `extract_attr` `extract_table` `screenshot`
`download` `eval` `assert_text` `assert_url`

值里可以用 `{{变量名}}` 引用 recipe `vars` 或前面步骤 `save_as` 出来的变量。

## 规则

- recipe 一旦稳定，就不要每班次重写；坏了就修 recipe。
- 登录态过期时，重新执行一次 `edward browser login` 即可。
- 不要把 cookie / 密码写进 recipe 或仓库；用 `--platform` 的登录态文件。
- 下载、截图路径用相对项目根目录的路径，方便复现。
