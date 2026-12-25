# Edward tools

这些工具由 Edward 的调度器 / agent 调用，随安装包一起落到 `.opencode/tools/`。

## it_platform.py · IT 平台自动化

用 Playwright（默认）或 Selenium WebDriver 模拟人类操作各种 IT 平台：

- **登录范式**：`edward browser login` 打开真实浏览器，人扫码 / 输账号，登录态存成
  cookie + `storage_state`。
- **操作范式**：`edward browser do` 拿着已保存的登录态执行 recipe 脚本，
  不需要 AI 参与，可挂定时刷新、cron 或指标采集。
- **一次固化，长期复用**：探索出的流程写成
  `edward/execution/automation/*.json`，之后只跑脚本。

示例：

```bash
edward browser install                       # 安装 chromium 内核
edward browser login --platform jira --url https://jira.example.com/login
edward browser list
edward browser do --platform jira --script edward/execution/automation/tickets.json
edward browser cookies --platform jira
```

依赖（按需安装，工具本身只依赖标准库）：

```bash
python3 -m pip install playwright && python3 -m playwright install chromium
# 或使用 WebDriver 引擎
python3 -m pip install selenium
```

登录态保存在 `.opencode/state/platforms/`，属于敏感数据，不要提交。
