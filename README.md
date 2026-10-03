# Codex Model Monitor

Windows 上的非官方 Codex 模型监控悬浮窗，使用 Python / Tkinter。它是独立桌面程序，不是 Codex 官方扩展。

## 功能

- 展示模型评测分数、任务成本和耗时，每 10 分钟尝试刷新。
- 每次启动或守护重启立即发起 AA 刷新，不等待周期；使用 no-cache 请求头，并避免重复请求。
- 设置中选择显示模型、横向或竖向排列、紧凑尺寸；有分数的卡片按分数排序，无分数的卡片排在后面。
- 支持 GPT-6.1 Sol low / medium / high / xhigh / max、GPT-6 Luna max，以及 Astra low / medium / high / xhigh / max / ultra。
- 设置中还可选择 GPT-5.6 Luna max 和 GPT-6 Sol none / low / medium / high / xhigh / max；与新型号独立保留，不自动迁移勾选。
- GPT-6.1 Sol 五档读取 AA 的 `gpt-6-1-sol` 系列页面和 release 身份，与客户端 `gpt-6.1-sol` 显式映射；不继承 GPT-6 Sol 的分数或速度数据。
- 6.1 Sol 卡片与其他模型使用相同的 AA成本/题、分钟格式；官方 API 输入/输出价格保留在右键“GPT-6.1 Sol 官方信息”中。
- 拖动定位，保存布局；设计为跟随 Codex 窗口显示、隐藏及移动。
- 点击卡片尝试切换模型和推理强度；闪电切换普通/快速模式，点亮为红色。
- Ctrl+Alt+M 显示/隐藏；齿轮打开设置。
- 显示第三方 24h / 48h 重置概率，可通过已配置的 Hermes 发送飞书提醒。

## 安装与运行

### 一键部署（Windows）

先安装带 Tcl/Tk 的 Python 3.10+，启用 PATH，并安装 Codex 桌面应用。在 PowerShell 中粘贴：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -Command "& ([scriptblock]::Create((Invoke-WebRequest -UseBasicParsing 'https://raw.githubusercontent.com/zbx0011/codex-model-monitor/main/deploy.ps1').Content))"
```

这会下载本仓库最新版，在 `%LOCALAPPDATA%\CodexModelMonitorApp` 的独立版本目录中安装依赖、启动悬浮窗并注册登录启动。不需要管理员权限，不覆盖个人配置。该命令会执行下载的代码，请先审阅 `deploy.ps1`。已有 Python 是前置条件，不自动安装系统软件。重复执行会安装新版本并更新启动入口；旧版本保留，不自动删除。更新已有运行版本时请先退出旧悬浮窗及其守护程序，避免双实例。

仅验证安装、不启动或改开机启动：下载 `deploy.ps1` 后运行 `powershell -ExecutionPolicy Bypass -File .\deploy.ps1 -ValidateOnly`。

### 手动安装

需要 Windows、Python 3.10+（包含 Tkinter）和 Codex 桌面应用。建议先在普通终端手动运行，确认适配当前客户端。

```powershell
python -m pip install -r requirements.txt
python codex_model_monitor.py
```

注册 Windows 登录启动并启动守护程序：

```powershell
powershell -ExecutionPolicy Bypass -File .\install_codex_model_monitor.ps1 -StartNow
```

安装脚本仅建立指向当前目录的启动快捷方式，因此安装后请勿移动目录。守护程序负责异常退出后重启；悬浮窗主动关闭后，会等待 Codex 退出再启动。位置和选项保存在 `%LOCALAPPDATA%\CodexModelMonitor`。

取消登录启动（不会结束已运行进程或删除配置）：

```powershell
powershell -ExecutionPolicy Bypass -File .\uninstall_codex_model_monitor.ps1
```

## 数据口径与局限

- [Artificial Analysis](https://artificialanalysis.ai/)：所有卡片统一使用精确模型/档位的 AA 智力指数、每题加权成本和每题加权解码时间，不读取或回退 Radar。指数不是 IQ，不能与旧 Radar 分数直接比较。卡片标注 `AA`，缺失模型或字段显示“—”。
- AA成本/题不是每百万 token 单价、订阅额度消耗或你的账单；分钟不包含首 token 等待和其他开销，不是 Codex 整项任务耗时。抓取时间不等于评测日期，未公开评测日期时明确注明。
- 卡片和底栏不显示基准日期或抓取时间，仅保留模型耗时及更新状态。新增型号不改变已有显示勾选。
- AA 没有独立 Fast 实测数据，闪电模式成本/时间显示“—”，智力指数仍注明 `AA·标准`；不再套用 Radar 速度比或价格倍率。
- [Codex Reset Monitor](https://codexreset.org/)：第三方实验性预测，不保证实际重置。来源超过两小时、数据无效或请求失败时不触发新提醒。

上游页面、模型名称、价格与客户端 UI 可能变化，功能可能需要维护。新增 Astra xhigh / max / ultra 尚未全部完成真实桌面点击验证。

## 飞书提醒（可选）

如果本机 Hermes 已配置飞书，程序可复用它发送提醒，不包含任何账号或凭据。可通过 `HERMES_EXECUTABLE` 指定程序，通过 `HERMES_FEISHU_TARGET` 指定目标，默认 `feishu`（Hermes 默认频道）。

24h 或 48h 概率严格大于 90% 时尝试提醒；成功发送后滚动 24 小时最多一次。**安装前请确认 Hermes 默认接收目标：满足条件时会自动发送。**

## 桌面自动化注意事项

切换功能依赖 Windows UI Automation、菜单文字和部分键盘操作；不支持保证所有语言、缩放比例或 Codex 版本。切换时请避免同时操作鼠标键盘。

**此版本保留个人使用时的行为：Ultra 切换流程可能自动点击“使用完整访问权限”确认按钮。若不接受此权限行为，请勿使用 Ultra 卡片切换，并先修改相应确认逻辑。**

本仓库只发布源代码及安装说明，不包含个人设置、凭据、运行日志、截图或 Hermes 配置。与 OpenAI 及上述第三方数据站没有官方关联。

## 检查

```powershell
python -m py_compile codex_model_monitor.py codex_model_monitor_watchdog.py
python -m unittest discover -s tests
```
