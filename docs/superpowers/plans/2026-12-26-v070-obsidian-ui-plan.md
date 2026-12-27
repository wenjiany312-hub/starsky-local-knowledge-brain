# 星空本地知识大脑 v0.7.0「曜石星穹」旗舰 UI 重构实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 按用户拍板的「方案 A · 曜石星穹（双态悬浮岛工作台）」完成 `index.html` 生产级视觉重构，并将项目版本统一升级至 `v0.7.0`，在零功能回归、双平台 CI 全绿与 `pre_release_audit.py` 0 违规的前提下安全快进 `origin/main`（保持仓库 `PRIVATE`），并生成兼容旧版的 Windows 离线恢复包。

**Architecture:** 保留既有 `web_app.py`、SQLite/FTS5 索引架构与所有前端 DOM ID/API 契约，在 `index.html` 中以“外层环境壳层 + 1px 顶部微光高光边（Specular Rim Light）+ 圆角三岛工作区 + 聚光灯指挥舱 + 真实数据驱动 3 卡 Bento 知识脉冲 + macOS 双栏系统设置中心”实现「星穹暗夜 / 暖曜昼白」双态精工界面。

**Tech Stack:** 原生 HTML5 / CSS3 Custom Properties / Vanilla JS（`index.html`）、FastAPI + SQLite FTS5（零后端破坏）、Python 3.12 + `uv` + `pytest` + Headless Chrome 实测渲染。

**Spec:** `docs/superpowers/specs/2026-12-26-flagship-ui-redesign-design.md`

## Global Constraints

- 严格遵循 `ui-ux-pro-max` 与 `gemini-frontend-design`：最多 2 套字体族、全界面数字 `font-variant-numeric: tabular-nums`、千分位格式化真实后端统计、全套 `1.5px` 细线 SVG 图标、严禁 `transition: all`、尊重 `prefers-reduced-motion`、WCAG AA 对比度 `>= 4.5:1`。
- 严禁硬编码假馆藏数字（如 `135,101` / `1,539,737`）：`#statFiles`、`#statChunks`、Bento 知识脉冲、高频复查与最新便签必须 100% 绑定 `/api/system_info`、`/api/search/history`、`/api/notes` 返回的真实数据；空库（`0` 篇）时展示清爽新手引导卡。
- 100% 保留 v0.6.2 全部真实功能与既有 DOM ID 契约（含 `btnImportMenu`、`windowDropOverlay`、`noteQuickInput`、`btnTogglePageWidth`、`readerMarkdownEditor`、`readerChatDock`、`helpModal`、`settingsTabHelp`、`backupPanel`、`serviceNotice`、`taskTabs` 与弹窗拖选防误关保护）。
- 仓库必须始终保持 `PRIVATE`，绝不触碰原件目录或真实用户配置，所有跟踪文件通过 `scripts/pre_release_audit.py` 0 违规审计（零个人路径、零真实密钥、零 AGPL 依赖）。

## Review Focus

1. 空库（`total_files === 0`）与大库（`total_files >= 1000`）双态切换：空库不得显示空 Bento 统计卡片，大库数字必须正确千分位格式化（`1,234`）且不撑破左侧栏。
2. 暗夜/昼白双态主题切换持久化：刷新后维持 `localStorage["starsky_theme"]`，且无 `localStorage` 权限时（隐私模式）不阻断事件绑定。
3. macOS 双栏设置中心响应式与拖选防误关：在 `960px` 紧凑宽度下导航与右侧内容不重叠、不溢出；在输入框内拖选文字松开到遮罩层外不会误关设置弹窗。
4. `uv.lock` 与 `pyproject.toml` 版本冻结同步：升级 `0.7.0` 后必须同步刷新 `uv.lock`，确保 CI 中 `uv sync --frozen` 100% 通过。
5. Windows 离线恢复包兼容性：`OLD` 覆盖 `v0.6.0`（2 个历史 SHA）、`v0.6.1` 与 `v0.6.2`（2 个历史 SHA），`TARGETS` 覆盖 `v0.6.1`、`v0.6.2` 与本次 `v0.7.0` 最终提交 SHA，确保 `tests/test_recovery.py` 全部通过。

---

### Task 1: 方案 A「曜石星穹」生产级样式系统与布局升级 (`index.html`)

**Files:**
- Modify: `index.html`（`<style>` Token 与组件样式层、顶栏/左栏/中央聚光灯+Bento首屏/双栏设置弹窗 HTML 骨架、真实数据千分位与 Bento 脉冲 JS 渲染逻辑）
- Test: `tests/test_v07_flagship_ui.py`

**Interfaces:**
- Consumes: `/api/system_info` (`total_files`, `total_chunks`, `knowledge_sources`, `app_version`, `ai_model`, `boundary`), `/api/search/history`, `/api/notes`.
- Produces: 双态主题属性 `html[data-theme="dark" | "light"]`、千分位格式化函数 `formatCount(n)`、真实数据驱动的 `renderBentoPulse()`（在 `refreshSystemInfo` / `refreshSearchHistory` / `refreshNotes` 后自动刷新）。

- [ ] **Step 1: 编写 v0.7.0 旗舰 UI 与版本一致性回归测试 `tests/test_v07_flagship_ui.py`**
  验证方案 A 双态 Token（`#090A0F`、`#10131C`、`#ECEAE4`、`#FCFBF8`、`tabular-nums`）、双栏设置弹窗结构、Bento 脉冲容器、零硬编码假统计数字、`node --check` 语法零错误以及 `0.7.0` 全仓库版本同步。
- [ ] **Step 2: 运行测试确认红灯（基线失败）**
  Run: `uv sync --extra dev --python 3.12 && uv run pytest tests/test_v07_flagship_ui.py -v`
- [ ] **Step 3: 升级 `index.html` CSS Token、悬浮岛三栏布局、清爽三区顶栏、聚光灯指挥舱、3 卡真实数据 Bento 首屏与 macOS 双栏设置中心**
  - 保留全部既有功能 ID、弹窗拖选保护、错误诊断条、断连恢复逻辑与诚实边界文案；
  - 默认主题支持「星穹暗夜 / 暖曜昼白」一键切换与 `localStorage` 持久化；
  - 去除 UI 控件中的杂乱彩色 Emoji，统一 `1.5px` SVG 细线图标与克制左侧状态条；
  - 全面消除 `transition: all` 并添加 `@media (prefers-reduced-motion: reduce)`。
- [ ] **Step 4: 用 `node --check` 校验内联 JS 零语法错误**

### Task 2: 版本统一升级至 `v0.7.0`、锁文件与文档同步及恢复工具升级

**Files:**
- Modify: `pyproject.toml`, `updater.py`, `mcp_server.py`, `uv.lock`, `CHANGELOG.md`, `README.md`
- Modify: `scripts/recovery/recover.py`, `scripts/recovery/README.txt`
- Modify: `tests/test_v04_ui_backup_presets.py`（更新色板与 `0.7.0` 版本断言，100% 保留所有功能护栏断言）

- [ ] **Step 1: 同步升级 `0.7.0` 版本号与变更日志，执行 `uv lock` 保证冻结锁文件一致**
- [ ] **Step 2: 升级 `scripts/recovery/recover.py` 的 `OLD` 与 `TARGETS` 集合以覆盖 `0.6.0 / 0.6.1 / 0.6.2 -> 0.7.0`**
- [ ] **Step 3: 更新 `tests/test_v04_ui_backup_presets.py` 适配 v0.7.0 方案 A 色板与版本号**
- [ ] **Step 4: 运行全量测试与发布前合规审计**
  Run: `uv sync --frozen --extra dev --python 3.12 && uv run pytest -v && uv run python scripts/pre_release_audit.py`
  Expected: 全部测试通过，审计 0 违规。

### Task 3: 本机真实隔离服务 + Headless Chrome 双态多视口实测与高清截图留证

**Files:**
- Artifact (chat scratch only, untracked): `v070-live-dark.png`, `v070-live-light.png`, `v070-live-settings.png`

- [ ] **Step 1: 在临时隔离数据目录启动真实 `web_app.py` 实例并写入合成测试文档、搜索历史与便签**
- [ ] **Step 2: 通过 Headless Chrome CDP 在 `1440x900`、`1280x800`、`960x720` 实测暗夜/昼白双态首页直搜、AI 整理+便签与双栏设置中心，断言零控制台报错、零横向溢出、零关键元素重叠**
- [ ] **Step 3: 导出 3 张高清实测截图至聊天 scratch 目录并关闭临时测试服务**

### Task 4: 私有仓库双平台 CI 绿灯验收、Windows 恢复包构建与 `--ff-only` 快进 `origin/main`

- [ ] **Step 1: 提交全部变更至当前分支 `wenjiany312-hub/ui-flagship-redesign`，推送前核验仓库 `PRIVATE`**
- [ ] **Step 2: 推送分支并触发 GitHub Actions 双平台 CI（`macos-latest` + `windows-latest`），等待全部 Job 绿灯通过**
- [ ] **Step 3: 确认最终 `v0.7.0` commit SHA，打包生成 Windows 离线恢复包 `Starsky-Recovery-Windows-0.7.0.zip` 并输出 SHA-256**
- [ ] **Step 4: 安全 `--ff-only` 快进 `origin/main` 至 `v0.7.0`，复核远端 `main`、CI 状态及仓库 `PRIVATE` 属性**
