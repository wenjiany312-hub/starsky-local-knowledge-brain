# 星空本地知识大脑 · macOS & Windows 安装与使用指南

> **验证状态透明说明**
> - **`[macOS 已本机实测]`**：依赖锁定 (`uv.lock`)、`doctor.py`、`scripts/build_icons.py`（`sips` + `iconutil` 生成 `brain.icns`）、`scripts/build_macos_app.py`、`install-macos.command` / `uninstall-macos.command` 沙盒全链路、`.app/Contents/MacOS/launcher` 真实拉起/单实例复用/端口顺延/`/api/shutdown` 零残留退出，均已在 Apple Silicon macOS (Python 3.12.14) 完成实机验证。
> - **`[Windows 待真机验收]`**：`install-windows.cmd`、`scripts/create_windows_shortcut.ps1`、`uninstall-windows.cmd`、`assets/brain.ico` 多尺寸图标与 Windows 标准数据目录路径解析已实现并完成代码/静态检查，尚待在 Windows 10/11 真机上进行双击运行与 SmartScreen 实测。

---

## 一、程序与数据目录分离设计

升级程序源码或重装应用**不会覆盖**你的配置、知识库索引、便签贴与历史对话。数据目录解析优先级如下：

1. **环境变量覆盖（最高优先级）**：若设置了 `STARSKY_DATA_DIR`，所有用户数据均读写于该目录（常用于测试隔离或自定义磁盘）。
2. **便携绿色版模式**：若程序根目录存在空文件 `portable.flag`，数据直接保存在程序目录内（适合 U 盘/移动硬盘携带）。
3. **系统标准数据目录（默认推荐）**：
   - **macOS**：`~/Library/Application Support/StarskyBrain`
   - **Windows**：`%LOCALAPPDATA%\StarskyBrain`
   - **Linux**：`$XDG_DATA_HOME/StarskyBrain` 或 `~/.local/share/StarskyBrain`

数据目录内包含：`config.ini`、`brain_data/`（SQLite FTS5 索引与可选向量）、`knowledge_files/`、`notes.json`、`chat_history.json`、`models/`、`runtime.json` 与 `launcher_debug.log`。

---

## 二、macOS 一键安装与使用 `[macOS 已本机实测]`

### 1. 一键安装
- 方式 A（图形双击）：在 Finder 中双击项目根目录的 **`install-macos.command`**。
- 方式 B（终端执行，可跳过 90MB 向量模型预载）：
  ```bash
  ./install-macos.command --skip-model
  ```

安装脚本会自动完成：
1. 检测/安装 `uv` 与 Python 3.12；
2. 依据 `uv.lock` 创建隔离虚拟环境 `.venv`；
3. 可选预载本地向量模型 `BAAI/bge-small-zh-v1.5`（优先国内 `hf-mirror.com`，失败自动回落官方源；跳过也不影响纯本地 SQLite FTS5 毫秒直搜）；
4. 通过系统 `sips` + `iconutil` 生成 `assets/brain.icns`，在本机现场组装 `~/Applications/星空知识大脑.app` 并在桌面创建快捷图标；
5. 运行 `doctor.py` 输出环境体检报告。

### 2. 日常启动与退出
- 直接双击桌面或 `~/Applications` 中的 **`星空知识大脑.app`**，自动以独立桌面窗口模式打开（优先 Chrome / Edge `--app=` 无地址栏窗口，未安装则回落系统默认浏览器）。
- 重复双击图标会通过 `runtime.json` 识别已运行的健康实例并直接唤起窗口，不会重复启动后台进程；若默认端口被占用，自动顺延空闲端口。
- 点击页面右上角「停止本地服务」按钮即可优雅退出并自动清理 `runtime.json`。

### 3. 卸载
双击或运行 `./uninstall-macos.command`。**默认仅删除 `.app` 与桌面图标，保留你的用户数据目录**；如需同时清除数据，可在终端显式传入 `--purge-data`。

### 4. macOS Gatekeeper 与 TCC 权限说明
- **未签名首次打开提示**：本安装包暂未经过 Apple Developer ID 签名与公证。从浏览器下载解压后，首次双击 `install-macos.command` 或启动 `星空知识大脑.app` 如遇 macOS 提示未识别开发者，请右键点击文件选择「打开」，或前往「系统设置 → 隐私与安全性」点击「仍要打开」。脚本会保留系统的下载来源与隔离属性，不会擅自关闭系统安全机制。
- **TCC 目录访问权限**：当你在网页内点击「选择文件夹」关联「桌面 / 文稿 / 下载」目录时，macOS 可能首次弹出授权提示，点击「允许」即可；应用仅以只读方式扫描文档建立本地索引，绝不篡改原始文件。

---

## 三、Windows 一键安装与使用 `[Windows 待真机验收]`

### 1. 一键安装
- 双击项目根目录的 **`install-windows.cmd`**（命令行可使用 `install-windows.cmd --skip-model` 跳过 90MB 向量模型预载）。
- 脚本将自动：
  1. 检测/安装 `uv`（失败时自动回落探测本机 Python 3.11–3.13）；
  2. 创建 `.venv` 并安装全部依赖（无 `PyMuPDF` AGPL 风险）；
  3. 调用 `scripts\create_windows_shortcut.ps1` 在**桌面**与**开始菜单**生成 `星空知识大脑.lnk`（指向 `.venv\Scripts\pythonw.exe`，全程无黑色命令窗口，图标为多尺寸 `assets\brain.ico`）；
  4. 运行 `doctor.py` 输出自检报告。

### 2. 卸载
双击运行 **`uninstall-windows.cmd`**。默认移除桌面与开始菜单快捷方式、停止运行中的实例，并**安全保留 `%LOCALAPPDATA%\StarskyBrain`** 下的全部知识库配置与便签。

### 3. Windows SmartScreen 说明
首次双击未签名的 `.cmd` 脚本时，Windows Defender SmartScreen 可能弹出蓝色「Windows 已保护你的电脑」提示；点击「更多信息」→「仍要运行」即可继续本机开源脚本安装。

---

## 四、数据隐私与模型边界说明
- **纯本地直搜默认零外传**：安装后无需填写任何 API Key，即可离线完成全部文档扫描、中文直搜、右键定位原文件、便签贴沉淀与多格式导出。
- **严格离线防出境 (`strict_offline`)**：在页面右上角「模型与隐私设置」中开启后，后端代码层硬拦截任何非本机回环 (`127.0.0.1` / `localhost`) 的外部模型请求。
- **环境诊断命令**：随时可在项目目录运行 `.venv/bin/python doctor.py`（Windows 为 `.venv\Scripts\python.exe doctor.py`）或加 `--json` 查看完整诊断状态。
