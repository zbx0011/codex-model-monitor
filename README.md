# Codex Model Monitor

Windows 上的非官方 Codex 模型监控悬浮窗，使用 Python / Tkinter。它是独立桌面程序，不是 Codex 官方扩展。

## 功能

- 支持顶部横条、横向及竖向卡片。右键可调整布局、字号和显示档位。
- 支持 GPT-6.3 Astra、GPT-6.2 Astra / Sol、GPT-6.1 Terra / Sol、GPT-6 Astra / Sol / Luna 和 GPT-5.6 Luna 的相应档位。
- 展示 AA 智力指数、每题成本和解码耗时。每 10 分钟刷新，启动时先显示缓存。
- 点击卡片循环预览标准、加速及本机支持的超快档。智力分数保留，价格和耗时随档位更新。右键可查看费用详情。
- Ctrl+Alt+M 显示或隐藏。安装后也可从开始菜单打开 **Show Codex Model Monitor**。
- 底栏显示第三方 24h / 48h 全局重置概率，右键可查看来源和时间。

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

移除登录启动和开始菜单快捷方式（保留运行中的程序和配置）：

```powershell
powershell -ExecutionPolicy Bypass -File .\uninstall_codex_model_monitor.ps1
```

## 数据口径

- [Artificial Analysis](https://artificialanalysis.ai/) 提供对应模型和档位的标准评测。缺失指标显示「—」，缓存数据标「*」。
- 加速和超快的美元成本按 API 费率估算，耗时按生成速度折算。个人账单、套餐额度消耗和实际任务耗时需分别查看。
- [Codex Reset Observatory](https://codex.gussuriworks.com/en) 提供全局重置概率。缓存或来源延迟时标「*」，超过 24 小时的数据停止显示。个人额度周期请在 Codex 中查看。
- 部分卡片的右键菜单支持切换当前聊天模型。该入口依赖 Codex 桌面应用的菜单和 Windows UI Automation。

## 检查

```powershell
python -m py_compile codex_model_monitor.py codex_model_monitor_watchdog.py show_monitor.py
python -m unittest discover -s tests
```
