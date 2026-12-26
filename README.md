# 星空本地知识大脑 (Starsky Local Knowledge Brain)

> **本地优先的跨平台私有文档直搜、便签沉淀与可控 AI 整理工作台（MIT 开源）**
>
> *A local-first, cross-platform personal knowledge search, sticky-notes, and controllable AI synthesis studio with a built-in standard stdio MCP Server.*

---

## 一、核心亮点

- **⚡ 纯本地毫秒级直搜（无需 API Key 开箱即用）**：内置 SQLite FTS5 中英双字分词与可选本地 ONNX 语义向量模型（`BAAI/bge-small-zh-v1.5`）RRF 混合检索；增量指纹建库（未变更文件不重算）、原子落盘，支持按目录/文件勾选限定范围，右键一键定位系统原文件（Finder / 资源管理器）。
- **📚 13 种常见办公与知识格式解析**：支持 `.pdf`（`pypdfium2` + `pypdf`，保留页码并检测扫描版 PDF）、`.docx`（正文 + 表格）、`.pptx`（正文 + 表格 + 演讲者备注）、`.xlsx` / `.xls`（多 Sheet 保留名称）、`.xmind`（新版 `content.json` 多画布层级与备注 + 老版 XMind 8 `content.xml`，含 ZIP 防炸弹）、`.html` / `.htm`（去噪提取）、`.json`、`.md`、`.txt`、`.csv`、`.jsonl`、`.yaml`。
- **📝 便签条持久化归类 + 查找历史回溯**：本地 SQLite (`workspace.db`) 永久保存便签分类、标签、色标、置顶与原文溯源，支持多选便签合并导出或交给 AI 汇总；每次检索自动记入 `🕒 历史` Tab，支持一键复查与收藏归类。
- **🖥️ 专注阅读与多格式导出**：浅色纸白默认 + 柔和深色主题、顶栏左右对称面板收起、一键「专注模式」与单条长文案「全屏阅读」弹窗（`Esc` 退出）；支持导出 **Markdown (`.md`) / 离线 HTML (`.html`) / 打印导出 PDF / 本机 Canvas 长图 (`.png`) / Excel (`.xlsx`) & CSV (`.csv`)**。
- **🤖 本地轻量模型发现 + 开放多档位模型池**：并发探测本机 Ollama / LM Studio / llama-server 并标注 `0.5B–9B` 轻量推荐；支持 `compact`/`standard`/`deep` 上下文自适应、国产云端（DeepSeek / 阿里云百炼 / Kimi / 智谱 / MiniMax / 硅基流动）、海外云端与**开放式自定义聚合网关**，以及可选「本地提炼 → 强模型成稿」两段协作路由。
- **🔌 内置标准本地 MCP Server (`mcp_server.py`)**：零重量级额外依赖的 JSON-RPC 2.0 over stdio 服务端，安全暴露 5 个本地知识检索与便签工具给 Antigravity / Claude Desktop / Cursor / Codex，绝不暴露任何 API Key。

---

## 二、数据边界与隐私流向说明

我们明确拒绝“100% 绝对零泄密”等模糊宣传，用清晰可控的机制把决定权交给你：

| 使用模式 | 顶栏数据边界徽章 | 本机外发数据范围 | 说明与护栏 |
| :--- | :---: | :--- | :--- |
| **纯本地直搜（默认）** | 🟢 纯本地离线 | **不外发任何文档或问题** | 完全基于本机 SQLite FTS5 与本地 ONNX 向量模型，不需配置 API Key |
| **本地小模型 (`local`)** | 🟢 纯本地离线 | **仅本机回环 (`127.0.0.1`)** | 连接本机 Ollama / LM Studio / llama-server；loopback 强制绕过系统代理 |
| **严格离线开关 (`strict_offline=true`)** | 🟢 🔒 严格离线 | **硬拦截一切非本机请求** | 代码层在发包前强拦截单模型、连通测试、探测与二段路由中的任何外网 URL |
| **国内云端 (`cloud_cn`)** | 🔵 国内云端 | 仅发送当前问题 + 命中的精选参考片段 | 仅在你主动点击 AI 整理时发往你配置的国内厂商接口（如 DeepSeek / 百炼等） |
| **海外 / 聚合云端 (`cloud_global`)** | 🟠 海外/聚合云端 | 仅发送当前问题 + 命中的精选参考片段 | 发往你配置的 OpenAI / Gemini 或自定义 OpenAI 兼容聚合网关，请留意合规边界 |

> 提示：程序代码与用户数据目录彻底分离（优先级：`STARSKY_DATA_DIR` > 程序目录 `portable.flag` > 系统标准目录 `~/Library/Application Support/StarskyBrain` 或 `%LOCALAPPDATA%\StarskyBrain`），升级程序不会覆盖你的配置、索引或便签。

---

## 三、硬件与本地小模型选型参考

| 设备内存档位 | 推荐定位 | 推荐本地模型参考 | 建议上下文策略 (`context_profile`) | 验证状态 |
| :--- | :--- | :--- | :--- | :--- |
| **8 GB 内存** | 纯本地直搜为主 + 极轻量要点总结 | `qwen2.5:1.5b` / `qwen2.5:3b` / `gemma-2-2b-it` | `compact`（Top-3 / 2400 字） | 参考配置 |
| **16 GB 内存** | 日常纯离线检索整理主力 | `qwen2.5:7b` / `qwen3:8b` / `deepseek-r1:7b` | `compact` 或 `standard`（Top-5 / 6000 字） | 参考配置 |
| **24 GB+ 内存** | 离线深度整理 + 本地 BGE 向量混合检索 | `qwen2.5:14b` / `qwen3:14b` 或两段协作路由 | `standard` 或 `deep`（Top-8 / 12000 字） | 向量混合检索已在 **Apple M4 / 24GB** 实测（2.4–3.9 ms）；本地 LLM 待部署 Ollama 实测 |

---

## 四、快速上手（macOS & Windows）

完整安装、数据目录迁移、卸载与系统权限说明请见 **[docs/INSTALL_WIN_MAC.md](docs/INSTALL_WIN_MAC.md)**；将本地知识库接入外部 AI 宿主请见 **[docs/MCP_INTEGRATION.md](docs/MCP_INTEGRATION.md)**。

### macOS 一键安装与卸载
```bash
# 一键安装环境、生成图标并组装 ~/Applications/星空知识大脑.app 与桌面图标（可加 --skip-model 跳过 90MB 向量模型预载）
./install-macos.command --skip-model

# 日常启动：直接双击桌面或「应用程序」中的 星空知识大脑.app

# 卸载（默认安全保留 ~/Library/Application Support/StarskyBrain 用户数据）
./uninstall-macos.command
```

### Windows 一键安装与卸载
```bat
:: 双击运行，或命令行跳过 90MB 向量模型预载（自动生成桌面与开始菜单无黑框快捷方式）
install-windows.cmd --skip-model

:: 卸载（默认安全保留 %LOCALAPPDATA%\StarskyBrain 用户数据）
uninstall-windows.cmd
```

### 开发者命令行启动与自检
```bash
uv sync --frozen --extra dev --python 3.12
.venv/bin/python doctor.py
.venv/bin/python scripts/pre_release_audit.py
.venv/bin/pytest -v
.venv/bin/python launcher_service.py
```

---

## 五、透明验收状态表

| 验收维度 | 状态 | 实测说明 |
| :--- | :---: | :--- |
| **macOS 依赖锁定与零 AGPL 合规** | ✅ 已实测 | Apple M4 / Python 3.12.14：`uv.lock` + `doctor.py` + `pre_release_audit.py` 全绿，零 `PyMuPDF`/`fitz` |
| **13 种格式解析 / 便签 SQLite / 查找历史 / 导出 / 安全边界** | ✅ 已实测 | `pytest` 全套自动化用例基于 `tests/fixtures/` 合成脱敏夹具 100% 通过 |
| **本地 91MB BGE 向量模型 + RRF 混合检索** | ✅ 已实测 | Apple M4 实测拉取 `12.27s`、`91 MB` 磁盘、建库 `222.2 ms`、`hybrid_rrf` 查询 `2.41–3.87 ms` |
| **macOS 原生 `.app` 实装与单实例复用** | ✅ 已实测 | `plutil -lint OK`、零 `com.apple.quarantine`、`open -a` 真实启动与二次唤起单实例复用通过 |
| **标准本地 MCP Server (`mcp_server.py`)** | ✅ 已实测 | 真实子进程 stdio 端到端通过（兼容换行 JSON-RPC 与 `Content-Length` 帧，5 工具实测全绿） |
| **无头 Chrome CDP 新版 UI 端到端** | ✅ 已实测 | 浅/深主题、左右对称收起持久化、专注/全屏阅读、顶栏档位快切、设置 3-Tab，0 JS 控制台报错 |
| **Windows 10/11 真机安装与无黑框运行** | ⏳ 待真机验收 | 脚本与 `.ico` 已就绪并纳入 `windows-latest` GitHub Actions CI，待 Windows 真机双击与 SmartScreen 实测 |
| **真实本机 Ollama / 云端 API Key / 外部 MCP 宿主联调** | ⏳ 待联调 | 协议、代理绕过、离线硬拦截与二段路由已通过本机 Mock HTTP 实测；真实模型权重与外部密钥待用户按需接入 |

---

## 六、开源许可与第三方致谢

- 本项目源码基于 **[MIT License](LICENSE)** 开源。
- 全部第三方依赖与内置前端组件许可清单详见 **[THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)**（零 GPL / AGPL 依赖）。
- 安全设计说明见 **[SECURITY.md](SECURITY.md)**，贡献规范见 **[CONTRIBUTING.md](CONTRIBUTING.md)**。
