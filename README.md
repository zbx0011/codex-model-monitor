# Codex Model Monitor

Windows 上的非官方 Codex 模型监控悬浮窗，使用 Python / Tkinter。它是独立桌面程序，不是 Codex 官方扩展。

## 功能

- 展示模型评测分数、任务成本和耗时，每 10 分钟尝试刷新。
- 设置中选择显示模型、横向或竖向排列、紧凑尺寸；按分数降序展示。
- 支持 Astra low / medium / high / xhigh / max / ultra，Sol xhigh / max / ultra，以及 Luna max。
- 拖动定位，保存布局；设计为跟随 Codex 窗口显示、隐藏及移动。
- 点击卡片尝试切换模型和推理强度；闪电切换普通/快速模式，点亮为红色。
- Ctrl+Alt+M 显示/隐藏；齿轮打开设置。
- 显示第三方 24h / 48h 重置概率，可通过已配置的 Hermes 发送飞书提醒。

## 安装与运行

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

- [Codex Radar](https://codexradar.com/)：评测分数和耗时；接口失败时可能使用旧快照，需检查更新时间。
- [Artificial Analysis](https://artificialanalysis.ai/)：公开模型页的 `Cost per Task` 数据。金额是其测评任务成本，**不是每百万 token 单价，不是你的订阅额度消耗，也不是你的真实账单**。与 Radar 的任务集不同，不应直接混算。
- 快速模式成本使用普通成本乘 2.5 的估算；Astra 快速耗时按 2x 推算，其他模型使用已有快慢数据的比率。这些不是逐模型快速模式实测，也不是官方费率承诺。缺失档位不以其他档位代替。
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
