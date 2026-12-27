# 变更日志 (CHANGELOG)

## [v0.7.2] - 2026-12-27

- 修复 macOS 桌面入口 `星空知识大脑.app` 重复双击报 `Application is not responding` 的问题：`launcher_service.py` 新增 `--detach` 脱离后台服务并在 `scripts/build_macos_app.py` 启用 `LSUIElement = true`，冷启动与热重开均快速退出启动器并正常唤起窗口。
- 修复 macOS 后台服务在由外部编排器拉起后意外退出导致「选择文件夹 · 连接中断」的问题：脱离服务启动时剥离宿主编排器进程追踪环境变量，同时为系统目录选择器增加前置激活（`tell current application to activate`）、延长选择超时（后端 300 秒 / 前端 360 秒）与前端防重入锁；顺手为便签筛选、历史搜索与部分设置输入框补齐防浏览器误自动填充属性。
- 修复「AI 整理」底部发送边界提示文字在宽屏下偏左的问题，使其与聊天输入框及消息区居中轨道严格左对齐。
- 同步更新 Windows 离线恢复辅助包，支持受支持的 v0.6.0–v0.6.2 Windows Git 安装升级至 v0.7.0 / v0.7.1 / v0.7.2。

## [v0.7.1] - 2026-12-26

- 修复 macOS 原生 Bash 3.2 在 `set -u` 下运行 `install-macos.command` 时因空数组展开导致安装中途报错中断的问题，确保步骤 4/5 完整执行并刷新桌面入口指向新版本目录。
- 同步 `scripts/build_macos_app.py` 中 `Info.plist` 的 `CFBundleShortVersionString` / `CFBundleVersion` 与 `APP_VERSION` 一致（`0.7.1`），并保留系统下载来源与隔离属性。
- 强化 `launcher_service.py` 跨版本启动保护：检测到同一资料目录正由其他版本服务占用时，不再静默复用旧版服务或覆盖 `runtime.json`，而是明确提示用户先在原窗口停止本地服务后再启动新版。
- 新增 `scripts/macos/` 原生 Swift 启动器与 DMG 候选构建脚本（供后续签名公证路线使用，本版公开下载仍使用已验证的脚本安装包）。
- 同步更新 Windows 离线恢复辅助包，支持受支持的 v0.6.0–v0.6.2 Windows Git 安装升级至 v0.7.0 / v0.7.1。

## [v0.7.0] - 2026-12-26

- 全面升级为「曜石星穹 · 双态悬浮岛工作台」旗舰 UI（Linear / Raycast × LobeChat 精工架构），支持顶栏一键切换「星穹暗夜」与「暖曜昼白」双态主题并持久化，外层环境壳层托起三栏圆角悬浮岛，配 1px 顶部微光高光描边（Specular Rim Light）。
- 升级聚光灯指挥舱搜索框与真实数据驱动 3 卡 Bento 知识脉冲首屏（千分位展示真实文档数与切片数、最近检索复查芯片、最新/置顶灵感便签），空库自动切换为清爽新手引导卡，全局数字采用 `tabular-nums` 等宽排版。
- 重构设置中心为 macOS 系统设置级双栏弹窗（左侧 5 组垂直细线图标导航 + 右侧单栏分组面板），以克制左侧状态条替代传统大色块提示，全面保留 100% 既有检索、AI 整理、便签、备份与安全快进更新能力。
- 同步扩展 Windows 离线恢复辅助包支持范围，兼容从 v0.6.0 / v0.6.1 / v0.6.2 一步安全快进升级至 v0.7.0。

## [v0.6.2] - 2026-12-26

- 检查更新后 5 分钟内可复用已拉取的提交，应用时按完整 SHA 本地快进，避免二次拉取因网络或 TLS 中断失败。过期后重新拉取，目标变化请重新检查。
- 仅支持官方 GitHub 仓库的 main 分支。复核安装目录、来源、提交和工作区，拒绝分叉、未提交改动及异常引用。依赖同步使用冻结锁文件。
- 网络或 TLS 瞬断重试一次，分别提示超时、认证失败和分支分叉。旧版需先完成一次升级才能使用新版更新器。

## [v0.6.1] - 2026-12-26

- 本机连接异常时标出失败操作和重新连接入口。重连只刷新本地读取，不自动重发提问、检索或写入。启动恢复被打断可在原窗口重试。
- 保存便签或任务时保留未确认的输入，处理回执丢失。单个快照读取失败不再阻塞其他标签，可从「已关闭」找回未恢复任务。
- 模型测试、导出等耗时操作移出网页服务主循环。启动器等待尚未就绪的实例，重启沿用实际监听端口。修复拖放浮层残留和浏览器禁用本地存储造成的操作受阻。

## [v0.6.0] - 2026-12-26

- 左栏分开查找搜索和对话历史。新搜索保留提交日期、关键词和范围，支持找回关联任务。旧搜索只恢复当时保存的信息。
- 点「＋」并行搜索或整理不同主题，分别保存结果、勾选、来源、草稿和对话。切换不打断生成，重启不自动发送。
- 直搜支持连续加载，每次最多 18 项。按文件跨页去重，显示已加载数量和是否还有匹配。全选只作用于已显示结果，整理前提示实际取用数量。
- 更新前请备份。重启后核对顶栏 v0.6.0 和左栏历史入口，旧窗口请重新打开。

## [v0.5.0] - 2026-12-26

- 散落的文档，找得到，用得上。简化选文件夹、扫描、搜索与定位流程，区分全库统计与当前展示。
- 历史对话分段保存在本机，可检索、续问、删除和导出。首次改动时将旧版已保留的对话作为一段保存。降级前请备份。
- 新增个人与家庭资料，支持按文件手工纠正主题。可选模型仅在确认后根据单个文件名建议主题，不移动原件。
- 整段对话和单条、选中便签可导出离线 HTML 与 Markdown，保留逐轮来源。直搜转 AI 时先预览再发送。
- 修复高位端口顺延、Windows 系统目录导出限制和备份路径校验。

## [v0.4.1] - 2026-12-26

- 本地直搜在工作线程运行，耗时查询期间仍可探测服务。分别提示重复请求、索引读取异常、内存不足和连接中断。
- 升级后仅在原地址确认知识大脑进程已更换时自动刷新。桌面模式下若需换端口，启动器会打开新窗口。若旧标签页失联，请从原启动图标打开新页面，核对版本和文档数，无需删除索引或重扫。
- 修正超过 50,000 切片时跳过 JSON 镜像却误报空库的问题。大库使用 SQLite 检索，跳过遗留 JSON 和向量，不改写现有数据格式。
- 保留已有 Windows 批处理文件的 CRLF 原始字节，消除干净克隆被误判为有本地改动的情况。旧版若因此拒绝更新，请先核实本地差异，仅在确认没有实际改动时从 main 快进更新。

## [v0.4.0] - 2026-12-26

全面推进 Notion 暖纸极简交互重构、内置新手帮助与诚实边界声明、国产模型官方预设自动填地址（新增小米 MiMo）、全屏沉浸报告沟通与人工核对编辑、可折叠引用出处与宽屏画布、安全本地备份回滚恢复，以及 100 / 1,000 / 10,000 篇多规模分层压测实测。

### 核心升级
- **Notion 暖纸视觉净化 + 宽屏铺满 + 可折叠引用 (`index.html` + `sanitizer.js`)**：
  - 全站切换至 Notion 暖纸日间色板（`#FBFBF9` / `#FFFFFF` 画布、`#F7F6F3` 双侧暖石栏、`#EAE8E3` 细线边框、`#2F2E2B` 墨色与克制主题蓝）及柔和深色模式（`#191919` / `#202020`），统一全站细线 SVG 图标（`stroke-width="1.6"`）。
  - 彻底移除左上角 2×2 统计大卡片、堆叠按钮墙与虚线上传框，改为单行「知识库」极简头（`+ 导入` 紧凑下拉整合选择文件夹/粘贴路径/常用区向导/上传单文件 + `增量扫描`）与仅在拖拽文件经过窗口时浮现的全窗玻璃态上传层；无非知识格式杂项时自动隐藏清理按钮。
  - 右侧便签输入框默认折叠为单行 Notion/Keep 轻量快记条，点击或聚焦平滑展开标题/分类/色标/保存栏，保存或空闲自动收起。
  - 新增顶栏「宽屏铺满 / 标准页宽」切换（`localStorage` 持久化），标准页宽提升至 `980px`，宽屏/专注模式与全屏报告工作台展开至 `min(1440px, 96%)`；AI 报告参考出处超过 3 条时默认折叠为单行披露栏（展开后置于 220px 限高滚动容器内），点击正文 `[n]` 脚标依然即刻预览原文。
  - 修复 Markdown 冒号后紧跟数字加粗与偶发单边未闭合 `**` 边界（如 `广告前贡献：**12 元 / 单**`），杜绝正文露出原始星号。
- **内置使用说明与新手引导 (`index.html`)**：顶栏新增 `?` 细线帮助弹窗，并在设置中心新增独立「使用说明」Tab，清晰说明定位、4 步上手流程、本地与云端数据边界、费用归属及诚实能力边界（暂未内置扫描版 PDF OCR；本地速度随设备硬件与文档体量波动）。
- **国产模型预设官方地址自动填入 + 新增小米 MiMo (`model_adapter.py` + `index.html`)**：
  - `cloud_cn` 全量补齐并校准官方 OpenAI 兼容地址：DeepSeek (`https://api.deepseek.com/v1`)、阿里云百炼 (`https://dashscope.aliyuncs.com/compatible-mode/v1`)、Kimi (`https://api.moonshot.cn/v1`)、智谱 BigModel (`https://open.bigmodel.cn/api/paas/v4`)、MiniMax 开放平台 (`https://api.minimaxi.com/v1`, `MiniMax-M4`)、**小米 MiMo** (`https://api.xiaomimimo.com/v1`, `mimo-v2.6-flash`，附 Token Plan `https://token-plan-cn.xiaomimimo.com/v1` 提示)、硅基流动 (`https://api.siliconflow.cn/v1`) 与自定义国产接口。
  - 修复选择官方预设后残留 `localhost:53872/v1` 的顽疾：选中任意具名官方预设立即自动填入官方地址与建议模型，并展示「已自动填入官方接口地址，直接粘贴 API Key 即可」确认提示；重载已保存通道或自定义预设时保留原地址；新增云端外发与计费说明。
- **全屏沉浸报告 + 人工核对编辑 + 底部交互追问 (`index.html` + `exporter.py`)**：
  - 每张 AI 报告卡片右上角新增「全屏沟通与编辑」与「核对/编辑」快捷按钮；全屏工作台整合预览/编辑切换、保存修改（写回实时会话并持久化历史）、MD/HTML/PDF打印/PNG/表格快捷导出、贴入便签、复制与底部固定多轮追问 Dock。
  - 全部导出格式（MD / HTML / PDF / PNG / CSV / XLSX，其中 XLSX 自动附带「AI整理正文」工作表）均严格采用人工编辑后的最新正文，并完整保留全部源文件与页码出处；HTML 导出升级为 100% 离线安全 Markdown-to-HTML 出版级渲染引擎（支持真实 H1 标题自动提取、吸顶章节目录 TOC、GFM 表格、语义引用块、任务清单、代码块、CJK 加粗与 `[n]` 脚标锚点跳转），内置 3 套主题（`business_tabler` 商业报告版 / `notion_paper` Notion 纸白版 / `print_clean` 极简打印版）与「商业报告排版美化助理」场景预设。
- **安全本地备份与回滚保护恢复 (`backup_restore.py` + `web_app.py` + `index.html`)**：
  - 使用标准库 `sqlite3` 在线备份 API 打包 `index.sqlite` / `workspace.db` / `documents.json` / `chat_history.json` 与 `manifest.json`，**默认 `include_config=False` 排除 `config.ini` 零密钥泄露**（显式开启时附安全警告）。
  - 恢复前强制校验 Zip-Slip / 绝对路径 / 符号链接 / 白名单文件与 SQLite `PRAGMA quick_check`，自动保存 `pre_restore_rollback_<timestamp>.zip` 回滚快照后原子替换并热重载检索引擎；新增 `/api/backup/create`、`/api/backup/list`、`/api/backup/restore` 与设置中心「知识源与系统」UI 入口。
- **多规模分层压测实测 (`scripts/benchmark_scale.py` + `README.md`)**：
  - 扩展支持 `--tiers 100,1000,10000 --runs 3` 独立子进程分层压测与 Recall@5 准确度统计；Apple M4 24GB 实测 100 / 1,000 / 10,000 篇冷建库 `0.272s / 0.655s / 6.506s`，增量 `4.0ms / 17.0ms / 147.0ms`，本地 FTS5 直搜 P50 `1.078 / 2.554 / 4.541 ms`（P95 `2.106 / 4.702 / 9.275 ms`），峰值 RSS `107.45 / 158.03 / 305.62 MB`，SQLite 索引 `0.469 / 3.883 / 37.750 MB`（严格独立于 AI 推理与云端网络延迟）。

## [v0.3.0] - 2026-12-26

面向百万切片级真机规模与深度知识生产场景，完成检索十倍提速、搜索结果全选联动、本机自由路径导出、AI 深度扩散与中文排版修复、以及真正的多轮连续追问闭环。

### 核心升级
- **百万切片级 FTS5 检索十倍提速 (`vector_engine.py` + `indexer.py`)**：引入中文提问停用词过滤（`如何`/`怎么`/`的` 等）与两段式 FTS5 查询（去停用词后优先执行 `AND` 精准交集直搜，仅当命中不足目标篇数时回落去停用词实词 `OR`，大库杜绝无效全表 `LIKE` 扫描）；启用 SQLite 轻量读缓存（`temp_store=MEMORY`、`cache_size=-32000`）；清理非知识格式后自动执行 `chunks_fts('optimize')` 合并倒排段；前端展示检索原理与杂项清理提速提示。
- **搜索结果全选与多篇智能上下文分配 (`index.html` + `vector_engine.py` + `model_adapter.py`)**：直搜结果顶部新增「☑ 全选全部命中 / 取消全选」与实时已选计数，联动「✨ 基于已选 X 篇生成深度方案」（未勾选默认一键综合前 8 篇）；后端解除 5 条硬截断，支持最多 30 篇选中片段并按总字符预算动态公平分配每篇核心片段。
- **多格式导出自由选择本机保存路径 (`exporter.py` + `web_app.py` + `security_utils.py` + `index.html`)**：新增 `GET /api/export/default_dirs`、`POST /api/export/pick_dir`（原生目录选择器且绝不混入知识源）与 `POST /api/export/save_local`（支持 `.md`/`.html`/`.xlsx`/`.csv`/`.png` 直接落盘、安全拦截系统关键目录、同名自动 `_2` 防覆盖、导出成功后展示完整路径并支持「📂 打开所在文件夹」一键定位）。
- **AI 深度扩散方案 + 中文 Markdown 粗体排版修复 (`model_adapter.py` + `sanitizer.js` + `index.html`)**：修复 CommonMark 在中文标点紧贴 `**` 后接汉字（如 `**核心结论：**先用...`）时露出 `**` 星号的顽疾（同时安全保护代码块与行内代码），全面升级 `.md-body`/`.msg-content` 出版级排版与打印样式；AI 整理区新增「🚀 深度扩散方案（推荐）」与「📌 严格忠实原文」一键切换，释放强模型方法论/指标/SOP/风控扩散能力并彻底杜绝“无法点击跳转”等套话。
- **AI 整理区真正的多轮连续对话追问 (`vector_engine.py` + `web_app.py` + `index.html`)**：打通 `/api/ask_stream` 的 `history` 最近 8 轮上下文（按字符预算智能裁剪并严格遵守 `strict_offline` 护栏），连续追问自动承接前序方案与锁定参考文档，并在每条 AI 报告下方提供一键快捷追问芯片（深度扩写、整理成对比表、补充风控清单、精简执行摘要）。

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
