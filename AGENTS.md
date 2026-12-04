# AGENTS.md

本仓库为轻量级独立 Windows 桌面端守护工具 `codex-goal-resumer`，采用 **Python 3.10+ 标准库 + PowerShell 7+ (`pwsh`) `UIAutomationClient`**，用于在 OpenAI Codex / ChatGPT 桌面端的 5 小时速率限制自然重置后自动恢复暂停的 Goal。

用户文档与 CLI 快速上手见 [README.md](README.md)。

## 目录与文件职责

```text
.
├── config.example.json                    # 公开配置模板（严禁写入个人路径）
├── pyproject.toml                         # 零第三方依赖打包与 CLI 入口
├── src/codex_goal_resumer/
│   ├── cli.py                             # 参数解析、--inspect 诊断报告与日志初始化
│   ├── config.py                          # AppConfig 数据模型、JSON 加载与范围校验
│   ├── parser.py                          # 多语言限额解析、跨午夜推算与安全按钮匹配
│   ├── runner.py                          # GoalResumerRunner 状态机、单实例锁、防休眠守护
│   ├── uia_client.py                      # 调用 uia_bridge.ps1 的协议封装与反序列化
│   └── scripts/uia_bridge.ps1             # PowerShell 7+ (#Requires -Version 7.0) UIA 快照与触发桥接
└── tests/
    ├── test_parser.py                     # 限额文本解析、elapsed 防误判与黑名单测试
    ├── test_runner.py                     # 等待/恢复/演练/冷却/上限/锁文件测试
    └── test_uia_client.py                 # UIA JSON 载荷解析与配置校验测试
```

## 安全红线（必须遵守）

1. **严禁绕过限额或篡改客户端**：不得修改 ChatGPT / Codex 安装目录文件、不得读取或接触登录凭证/Cookie/Token、不得探测未公开内部端口，只允许通过标准 Windows UI Automation 等待限额自然重置后恢复。
2. **双端安全黑名单不可削弱**：`src/codex_goal_resumer/parser.py` 中的 `FORBIDDEN_BUTTON_KEYWORDS` / `FORBIDDEN_EXACT_NAMES` 与 `src/codex_goal_resumer/scripts/uia_bridge.ps1` 中的 `$ForbiddenKeywords` / `$ForbiddenExactNames` 必须保持语义同步，始终阻止点击 `重置使用量`、`升级`、`删除`、`充值`、`退出`、非恢复类 Goal 按钮（`清除目标`、`编辑目标`、`暂停目标`、`进行中的目标`、`已暂停的目标`、`目标使用受限`）以及 Windows 标题栏按钮（`最小化`、`最大化`、`恢复`/`向下还原`、`关闭`），且自定义 `--button-pattern` 不得绕过黑名单。
3. **默认无侵入与严格窗口匹配**：窗口匹配采用 `ProcessPattern` 与 `TitlePattern` 的 **AND** 逻辑（默认 `^(ChatGPT|Codex)$` 仅匹配客户端进程，严禁退回 `OR` 导致误抓浏览器/IDE 窗口）；默认只使用 UIA `InvokePattern`，不得在未显式传入 `--allow-mouse-fallback` 时移动或点击用户鼠标。
4. **公开仓库隐私红线**：不得提交个人绝对路径（如 `C:\Users\<user>\...`）、本机用户名、私有 IP/主机名、对话日志或本地覆盖配置；`config.local.json`、`logs/`、`*.lock` 必须保持在 [.gitignore](.gitignore) 内。

## 关键技术约束

- **零外部运行时依赖**：`pyproject.toml` 的 `dependencies` 保持为空，避免在 Windows Python 环境中引入 `comtypes` / `pywinauto` 兼容问题。
- **仅使用 PowerShell 7+ (`pwsh`)**：
  - 禁止回退或调用 Windows PowerShell 5.1（`powershell.exe`）；`src/codex_goal_resumer/uia_client.py` 仅解析 `pwsh`，且 `src/codex_goal_resumer/scripts/uia_bridge.ps1` 顶部保留 `#Requires -Version 7.0`。
  - 返回空集合时保留一元逗号 `return ,$matched`，并对 `foreach` 迭代项做 `$null` 判空；输出 JSON 时对空数组显式兜底（如 `{"windows":[]}`），保证序列化结构稳定。
- **Electron/Chromium 惰性无障碍树唤醒**：当首次 `FindAll(Descendants)` 返回极少节点（`<= 10`）时，`uia_bridge.ps1` 会向目标窗口及其 `Chrome`/`WebView` 子窗口发送 `WM_GETOBJECT`（`OBJID_CLIENT` 与 `UiaRootObjectId`）并执行 `AccessibleObjectFromWindow` 握手，等待 `450ms` 后重扫一次。
- **实态 Goal 栏优先与精确按钮匹配**：聊天历史中残留的旧限额横幅（如「你已达到使用上限……或稍后再试」）在 Goal 恢复后仍会保留在 DOM 中；当存在 `暂停目标` / `进行中的目标` 且无 `恢复目标` 时，必须判定为运行中（`is_limited=False`）。内置恢复按钮匹配必须使用精确标签匹配（不得子串匹配，防止误命中用户 Goal 提示词本身包含的「继续/繼續」）。
- **自底向上解析重置时间与防聊天记录干扰**：`parse_limit_status` 必须按 DOM 逆序（底部最新弹窗优先）扫描，且时钟时间提取仅允许在包含重置/限额上下文词（`RESET_TIME_CONTEXT_KEYWORDS`）的文本中进行，绝不匹配聊天正文里孤立的 `在 HH:MM` / `at HH:MM`。
- **确认恢复才计次与单轮快速重试**：点击「恢复目标」后须在后续轮询确认退出受限状态进入 `watching` 才累加 `resumes_performed`；若首击仅关闭了额度弹窗且 Goal 仍处于 `目标使用受限`，保留原排程并在 `min_click_interval_seconds`（默认 `60s`）后快速重试，超过 `max_retries_per_window`（默认 `5` 次）后自动退避 `fallback_wait_seconds`。
- **过期缓存时钟时间防呆与弹窗消失释放**：不带日期的 `HH:MM` 若跨日滚算后超过 `max_reset_horizon_hours`（默认 `6.5` 小时，如上午 10:13 闪现旧弹窗 `04:08` 被滚算成次日 `04:08`），须判为 `stale_clock_time` 而非死锁 18 小时；若原排程来自弹窗且连续 2 次轮询弹窗已消失、Goal 仍停在 `恢复目标`，须立即释放旧排程并探测恢复；若窗口 `buttons` 为空则返回 `uia_empty` 而非误报 `watching`。
- **最小化防冻结与 Goal 状态日志**：Chromium 窗口最小化后会冻结 UIA 树；当 `window.is_minimized` 为真时，`GoalResumerRunner` 必须返回 `window_minimized` 告警而不得误报 `watching`；传入 `--auto-restore-window` 时 `uia_bridge.ps1` 通过 `ShowWindow(SW_SHOWNOACTIVATE)` 无焦点还原窗口后再扫描。`[watching]` 日志附带实时 `goal='...'` 文本，便于直接从日志判断是否停滞。
- **避免误判 Goal 已运行时长**：界面中类似 `目标使用受限 ... • 4h 43m 49s` 的时长是 Goal 已运行时间，**不是**剩余等待时间；相对时长正则仅允许在明确带有重置/重试语义词（如 `resets in`、`后重试`、`后重置`）时生效。
- **跨午夜与刚过重置点处理**：`resolve_clock_time` 保留 `PAST_GRACE_MINUTES = 15` 宽限窗口，避免刚过重置点（如 `04:46` 重置、当前 `04:49`）被误滚到次日；连续限额状态下由 `GoalResumerRunner` 缓存 `_scheduled_resume_at` 防止长时间停留后误滚。

## 标准开发与验证流程

每次修改代码后，在仓库根目录执行以下验证：

```powershell
# 1. 运行全部单元测试（当前共 28 项）
$env:PYTHONPATH = "src"
python -m unittest discover -s tests -v

# 2. 用 PowerShell 7 校验脚本语法（应输出 0 errors）
pwsh -NoProfile -Command {
  $t = $null; $e = $null
  [void][System.Management.Automation.Language.Parser]::ParseFile("src/codex_goal_resumer/scripts/uia_bridge.ps1", [ref]$t, [ref]$e)
  if ($e.Count -gt 0) { $e; exit 1 }
  Write-Output "PS7 syntax errors: 0"
}

# 3. CLI 冒烟与只读桥接检查
python -m codex_goal_resumer --version
python -m codex_goal_resumer --inspect

# 4. 提交前空白与隐私检查
git status -sb
git diff --check
```

## 文档维护义务

- 新增或修改 CLI 参数、`AppConfig` 字段或默认阈值时，同步更新 [README.md](README.md) 与 [config.example.json](config.example.json)。
- 调整目录结构、安全黑名单、PowerShell 桥接协议或测试入口时，同步更新本文件。
