# codex-goal-resumer

轻量级 Windows 桌面端守护脚本：在 OpenAI Codex / ChatGPT 桌面端「目标（Goal）」因 5 小时速率限制暂停后，静默等待官方限额窗口自然重置，并在重置完成后自动恢复执行。

- **目标平台**：Windows 10 / 11（Python 3.10+ 标准库 + PowerShell 7+ `pwsh` 调用 `UIAutomationClient`）
- **核心原则**：零第三方依赖、不绕过速率限制、不接触账号凭证、不修改客户端程序，仅通过标准 Windows UI Automation 读取界面状态并在限额刷新后触发「继续目标」。

## 功能与原则

| 能力 | 说明 |
| :--- | :--- |
| 限额与重置时间识别 | 支持简体中文、繁体中文与英文提示（如 `目标使用受限`、`在 04:46后重试`、`将于 04:46 重置`、`Try again at 4:46 PM`、`Resets in 2h 15m`），支持跨午夜推算，且不会把 Goal 已运行时长（如 `• 4h 43m 49s`）误判为重置倒计时。 |
| 零外部依赖 UIA 桥接 | 核心状态机使用 Python 标准库，通过 PowerShell 7（`pwsh`）调用 `.NET UIAutomationClient`，无需 `pip install`。 |
| 优先无侵入式触发 | 优先调用按钮的 UIA `InvokePattern`（不抢占鼠标光标）；仅在显式开启 `--allow-mouse-fallback` 时才回退到坐标点击。 |
| 双端高危与标题栏黑名单 | Python 与 PowerShell 双端硬编码拦截 `重置使用量`、`升级`、`删除`、`充值`、`退出` 以及 Windows 标题栏按钮（`最小化`、`最大化`、`恢复`/`向下还原`、`关闭`），防止误触。 |
| Electron 无障碍树自动唤醒 | 默认严格按进程名 `^(ChatGPT|Codex)$` 匹配（不误抓其他窗口），并在检测到空渲染树时自动发送 `WM_GETOBJECT` / `AccessibleObjectFromWindow` 握手唤醒 Chromium 无障碍树。 |
| 完备防呆保护 | 支持 `--inspect` 只读探测、`--dry-run` 演练模式、单实例锁、最小点击冷却间隔（默认 `60s`）、单轮重试上限（默认 `5` 次后自动退避）、真正恢复成功才计次与 `--keep-awake` 防休眠。 |

## 项目结构

```text
codex-goal-resumer/
├── AGENTS.md                           # 代理开发规范与安全红线
├── README.md                           # 本说明文档
├── pyproject.toml                      # 包元数据与 CLI 入口定义
├── config.example.json                 # 配置模板（复制为 config.local.json 使用）
├── src/
│   └── codex_goal_resumer/
│       ├── __init__.py
│       ├── __main__.py                 # python -m codex_goal_resumer 入口
│       ├── cli.py                      # 参数解析、--inspect 报告与主入口
│       ├── config.py                   # 配置模型与校验
│       ├── parser.py                   # 限额文本解析与安全按钮匹配
│       ├── runner.py                   # 状态机、单实例锁、防休眠与守护循环
│       ├── uia_client.py               # PowerShell 7 UIA 桥接客户端
│       └── scripts/
│           └── uia_bridge.ps1          # PowerShell 7+ UIA 快照与触发脚本
└── tests/
    ├── test_parser.py                  # 解析与黑名单单元测试
    ├── test_runner.py                  # 状态机、冷却与单实例锁单元测试
    └── test_uia_client.py              # UIA 载荷解析与配置校验测试
```

## 快速开始

### 1. 运行单元测试

在仓库根目录执行（无需安装任何第三方依赖）：

```powershell
$env:PYTHONPATH = "src"
python -m unittest discover -s tests -v
```

可选本地可编辑安装（安装后可直接使用 `codex-goal-resumer` 命令）：

```powershell
python -m pip install --no-build-isolation --no-deps -e .
```

### 2. 第一步：只读探测桌面窗口（强烈推荐）

在你的交互式 Windows 桌面打开 ChatGPT / Codex 窗口，运行 `--inspect` 查看脚本识别到的文本、重置时间与候选按钮（**不会点击任何按钮**）：

```powershell
$env:PYTHONPATH = "src"
python -m codex_goal_resumer --inspect
```

如果客户端版本更新导致「继续（`▷`）」按钮的 `Name` / `HelpText` 与默认关键词不同，请根据 `--inspect` 输出的按钮名称，通过 `--button-pattern` 或 `config.local.json` 指定匹配正则。

### 3. 第二步：演练模式验证

```powershell
python -m codex_goal_resumer --dry-run --once
```

### 4. 第三步：启动持续守护

```powershell
# 使用命令行参数启动（防休眠 + 后台自动还原最小化窗口 + 写入本地日志 + 重置后多等 120 秒再点 + 不限总续跑次数）
python -m codex_goal_resumer --keep-awake --auto-restore-window --reset-buffer 120 --max-resumes 0 --log-file logs/resumer.log
```

或复制 [config.example.json](config.example.json) 为 `config.local.json`（已被 `.gitignore` 忽略），按需修改后启动：

```powershell
Copy-Item config.example.json config.local.json
python -m codex_goal_resumer --config config.local.json
```

### 常用 CLI 参数

| 参数 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `--inspect` | 关 | 只读模式：输出匹配窗口、限额解析结果和所有可见按钮列表。 |
| `--dry-run` | 关 | 演练模式：到点仅记录日志，不实际触发点击。 |
| `--once` | 关 | 仅执行一次轮询决策后退出（适合配合任务计划程序）。 |
| `--config <path>` | 无 | 从 JSON 配置文件加载参数，命令行参数优先级更高。 |
| `--button-pattern <regex>` | 内置多语言规则 | 自定义匹配「继续目标」按钮 `Name` / `HelpText` / `AutomationId` 的正则（仍受黑名单保护）。 |
| `--poll-interval <sec>` | `30` | 轮询间隔（秒），最小 `5`。 |
| `--reset-buffer <sec>` | `120` | 重置时间点后的额外缓冲秒数，避免时钟偏差提前点击。 |
| `--max-resumes <n>` | `0`（不限制） | 最大**已确认成功**自动续跑次数（`0` 表示持续守护不限制，可设为正整数限制轮次）。 |
| `--allow-mouse-fallback` | 关 | 当按钮不支持 UIA `InvokePattern` 时，允许唤醒窗口并点击按钮中心坐标。 |
| `--auto-restore-window` | 关 | 当检测到目标窗口被最小化时，自动通过 `SW_SHOWNOACTIVATE` 无焦点还原窗口，避免 Chromium 冻结 UIA 树。 |
| `--keep-awake` | 关 | 运行期间调用 `SetThreadExecutionState(ES_SYSTEM_REQUIRED)` 阻止系统休眠，同时**允许显示器正常息屏**（退出自动恢复）。 |
| `--keep-display-awake` | 关 | 在防休眠基础上额外强制屏幕常亮（附加 `ES_DISPLAY_REQUIRED`）。 |
| `--log-file <path>` | 无 | 输出日志到指定文件。 |
| `--lock-file <path>` | `%TEMP%\codex-goal-resumer.lock` | 单实例锁文件路径。 |

## 安全机制与注意事项

- **锁屏限制**：Windows 锁屏后系统会隔离桌面 UI Automation 与输入事件。使用本工具无人值守挂机时，请配合 `--keep-awake`（阻止整机休眠且允许屏幕正常息屏），并在 Windows「登录选项」中关闭离开后自动要求重新登录，同时保持 ChatGPT / Codex 窗口处于打开状态（不要最小化到托盘）。
- **绝不触发高危按钮**：内置安全黑名单始终拦截 `重置使用量`、`升级`、`删除`、`充值` 等按钮；即便自定义 `--button-pattern` 也无法绕过该拦截。
- **单实例保护**：默认通过锁文件防止重复启动多个守护进程造成重复点击；若旧进程异常退出，下次启动会自动清理失效 PID 锁。
- **隐私与 Git 提交**：`config.local.json`、`logs/`、`*.lock` 均已加入 [.gitignore](.gitignore)，请勿将包含本机路径或私有对话截图/日志的文件提交到公开仓库。
