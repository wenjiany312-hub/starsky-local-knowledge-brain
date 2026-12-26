# 变更日志 (CHANGELOG)

## [v0.1.0-rc2] - 2026-12-25

围绕「常用区 / 数据盘一键勾选扫描」与规模化可用性，补齐安全候选向导、自定义排除规则、可取消扫描及千篇级多格式真实压测。

### P2.5｜安全常用区/数据盘向导、自定义排除规则、可取消扫描与千篇压测
- **安全候选目录发现 (`GET /api/sources/candidates` + `security_utils.discover_roots`)**：仅检测常见用户资料区（桌面/文稿/下载）与非系统数据盘/外置卷是否存在，严禁预遍历未勾选目录；自动屏蔽 macOS 系统主盘与 Time Machine 备份卷、提示不建议扫描 Windows `C:\` 根目录，并支持 `custom_candidates` 测试隔离与批量关联知识源。
- **自定义排除规则与符号链接保护 (`[EXCLUDE_RULES]` + `GET/POST /api/config/excludes`)**：支持按目录名/路径片段与额外文件名敏感词排除；`indexer.py` 强制 `os.walk(..., followlinks=False)` 防符号链接死循环，自动跳过系统目录（`Windows`、`Program Files`、`AppData`、`Library`、`System`、`Applications` 等），并输出结构化 `scan_report`（区分过大跳过、扫描版 PDF、敏感词过滤、排除目录、权限/损坏失败与失败文件重试入口）。
- **可取消扫描与状态安全 (`POST /api/scan/cancel`)**：引入 `threading.Event` 取消信号，在目录遍历、逐文件解析与向量批次前安全中止，不损坏已有 SQLite 索引并保留已提交切片。
- **前端向导与明细 UI (`index.html`)**：左侧新增「🧭 常用区 / 盘符向导」入口弹窗（复选框 + 隐私安全说明 + 自定义排除规则 + 一键批量关联/扫描），扫描进度区新增「⏹ 取消扫描」与「跳过/失败明细摘要 + 重试失败」交互。
- **千篇级合成语料性能压测 (`scripts/benchmark_scale.py`)**：支持 10 种格式千篇级压测与自动清理，Apple M4 24GB 实测 1,000 份文档全量建库 `0.566 s`、改 1 增 1 增量更新 `0.016 s`、FTS5 本地直搜 50 次查询 P50 `1.418 ms` / P95 `2.146 ms`、SQLite 索引 `3.871 MB`、50 条结果 XLSX 导出 `3.73 ms`。

## [v0.1.0-rc1] - 2026-12-25

首个面向开源发布的候选版本，完成合规止血、跨平台工程化、全格式解析、便签与查找历史沉淀、本地模型发现与标准 MCP Server 接入。

### P0｜合规安全止血、模型适配层、纯本地直搜、多格式导出与新版 UI
- **依赖与许可合规**：彻底移除 `PyMuPDF` (`fitz`, AGPL-3.0) 与直接依赖 `requests`，改用 `pypdfium2`（Apache-2.0 / BSD-3-Clause）+ `pypdf` 兜底解析 PDF，`httpx`（BSD-3-Clause）统一流式通信；新增 `pyproject.toml`、`config.example.ini`、`THIRD_PARTY_LICENSES.md`。
- **模型适配与 6 项核心阻断修复**：支持 `local` / `cloud_cn` / `cloud_global` 三模式预设、本地空 Key 放行/云端空 Key 拦截、URL 智能规范化、loopback 绕过系统代理、`strict_offline` 严格离线防出境硬拦截、SSE `data:`/`data: ` 与 `reasoning_content`/`<think>` 拆分及 `/api/config/model`、`/api/models/test`、`/api/models/local_discover`。
- **解析与纯本地毫秒直搜**：补齐 Word 表格（`doc.tables`）、多 Sheet Excel、PDF 页码保留与扫描版无文本 PDF 检测、移除 50 切片硬上限；实现 SQLite FTS5 中英分词 + 可选本地向量 RRF 混合检索、增量指纹复算与原子落盘；新增白名单 `/api/open_location`、`/api/open_file`、`/api/pick_folder`、`/api/shutdown`。
- **多格式导出与新版 UI**：支持 MD / 离线 HTML（含 `@media print` PDF 打印）/ CSV (UTF-8 BOM) / XLSX / 本机 Canvas PNG 导出；推出浅色纸白默认 + 深色主题的新版工作台与离线 `sanitizer.js` XSS 防护。

### P1｜双平台一键安装、跨平台启动器与图标管线
- 新增 `uv.lock` 依赖锁定与跨平台自检脚本 `doctor.py`（支持 `--json`）。
- 升级 `app_paths.py` 实现程序与数据目录解耦（`STARSKY_DATA_DIR` > `portable.flag` > OS 标准目录）；升级 `launcher_service.py` 实现 `runtime.json` 单实例复用、端口自动顺延、Chrome/Edge `--app=` 独立窗口唤起与优雅退出清理。
- 新增 `scripts/build_icons.py`（生成多尺寸 `.ico` 与 macOS `sips`+`iconutil` `.icns`）、`scripts/build_macos_app.py`、`install-macos.command` / `uninstall-macos.command`、`install-windows.cmd` / `scripts/create_windows_shortcut.ps1` / `uninstall-windows.cmd` 与 `docs/INSTALL_WIN_MAC.md`。

### P2｜UI 专注阅读 + SQLite 便签/历史 + 全格式解析 + 本机模型发现与标准 MCP Server
- **P2-A**：顶栏右上角对称折叠右侧栏按钮（`localStorage` 持久化）、专注模式与单条长文案全屏阅读弹窗（`Esc` 退出）；`notes_store.py` 将便签与查找历史持久化至本地 SQLite (`workspace.db`)，支持分类归档、标签、关键词过滤、多选便签合并导出/交给 AI 汇总，以及右侧 `🕒 历史` Tab 一键复查与收藏。
- **P2-B**：扩展解析 `.xmind`（新版 `content.json` 多画布层级与备注 + 老版 XMind 8 `content.xml` + ZIP 防炸弹）、`.pptx`（MIT `python-pptx` 提取正文、表格与演讲者备注）、`.html`/`.htm`（去 `<script>`/`<style>` 保留标题）与 `.json` 结构化文档；前端新增彩色格式图标与目录格式筛选胶囊。
- **P2-C**：升级本机多端口并发自动发现（Ollama `/v1/models` + `/api/tags`、LM Studio、llama-server）与 `0.5B–9B` 轻量推荐标注、上下文自适应策略（`auto`/`compact`/`standard`/`deep`）、多档位模型池 (`model_profiles`) 与开放式自定义聚合网关预设、可选两段协作路由 (`local_then_cloud`)；新增零重量级依赖的标准本地 MCP Server (`mcp_server.py`，5 个安全工具 + `/api/mcp/config` + `docs/MCP_INTEGRATION.md`)。

### P3｜开源治理、双平台 CI 与发布前安全审计
- 正式采用 MIT License（`LICENSE`），补齐 `README.md`、`CONTRIBUTING.md`、`SECURITY.md`、`CHANGELOG.md`。
- 新增双平台 GitHub Actions CI（`.github/workflows/ci.yml`，覆盖 `macos-latest` 与 `windows-latest`）与发布前自动化安全/隐私/许可审计脚本（`scripts/pre_release_audit.py` + `tests/test_p3_release_audit.py`）。

### 本版本实测边界说明
- **macOS (Apple M4 / 24GB / Python 3.12.14)**：P0–P3 自动化测试全绿、`BAAI/bge-small-zh-v1.5` 真实下载与 `hybrid_rrf` 混合检索实测（2.4–3.9 ms）、原生 `.app` 实装与单实例启停实测、无头 Chrome CDP 端到端 0 报错验证。
- **待后续真机验证**：Windows 10/11 真机脚本实测与 SmartScreen 体验、真实本机 Ollama / LM Studio 守护进程流式 TTFT、真实第三方云端 API Key 与外部 MCP 宿主连接实测。
