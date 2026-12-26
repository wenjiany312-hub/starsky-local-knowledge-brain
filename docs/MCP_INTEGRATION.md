# 星空本地知识大脑 · 本地 MCP Server 接入指南 (`docs/MCP_INTEGRATION.md`)

星空本地知识大脑内置了零重量级额外依赖的标准 **MCP (Model Context Protocol) JSON-RPC 2.0 over stdio** 服务端（`mcp_server.py`），可直接把你的本地私有文档知识库与 SQLite 便签贴安全暴露给外部 AI 集合工具（如 **Antigravity / Claude Desktop / Cursor / Codex**）。

---

## 一、安全边界承诺

- **纯本地 stdio 通信**：不开放外网监听端口，仅由本机 AI 宿主以子进程方式拉起通信。
- **绝不暴露任何密钥**：`mcp_server.py` 与 `GET /api/mcp/config` 均不读取、不返回 `config.ini` 中的任何大模型 API Key。
- **严格只限已入库范围**：`read_document_chunks` 仅查询 SQLite 知识索引表，绝不按任意路径读取未入库的磁盘文件。

---

## 二、对外暴露的 5 个本地工具

| 工具名 | 作用 | 主要参数 |
| :--- | :--- | :--- |
| `search_knowledge` | 毫秒级纯本地全文检索，返回命中摘要、文件名、页码/画布/Sheet 与耗时 | `query`, `top_k?`, `folders?` |
| `list_knowledge_catalog` | 列出已入库文档清单、切片数与后缀分布统计 | `ext?` |
| `read_document_chunks` | 读取指定已入库文档的原文切片与位置定位 | `file_name`, `limit?` |
| `list_sticky_notes` | 读取本地 SQLite 便签贴（支持分类、标签、关键词筛选） | `category?`, `tag?`, `query?` |
| `save_sticky_note` | 将外部 AI 整理的结论沉淀保存回本地便签贴 | `title`, `content`, `category?`, `tags?`, `color?`, `source_ref?` |

---

## 三、快速接入配置（一键复制）

在星空知识大脑网页右上角打开 **「设置」→「🔌 MCP 接入」**，即可直接点击 **「一键复制 MCP 配置 JSON」**（后端 `/api/mcp/config` 会自动填入本机 `.venv` Python 路径、`mcp_server.py` 路径与当前 `STARSKY_DATA_DIR`）。

示例标准 MCP 配置结构（适用于 Claude Desktop `claude_desktop_config.json` / Cursor `.cursor/mcp.json` / Antigravity MCP 配置）：

```json
{
  "mcpServers": {
    "starsky-knowledge-brain": {
      "command": "/path/to/starsky-local-knowledge-brain/.venv/bin/python",
      "args": [
        "/path/to/starsky-local-knowledge-brain/mcp_server.py"
      ],
      "env": {
        "STARSKY_DATA_DIR": "/Users/你的用户名/Library/Application Support/StarskyBrain"
      }
    }
  }
}
```

> Windows 上 `command` 为 `.venv\Scripts\python.exe`，`STARSKY_DATA_DIR` 为 `%LOCALAPPDATA%\StarskyBrain`（若省略 `STARSKY_DATA_DIR`，服务端会自动按当前操作系统解析默认标准数据目录）。
