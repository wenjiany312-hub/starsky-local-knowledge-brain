# 安全策略与隐私边界声明 (SECURITY)

## 一、核心安全设计原则

1. **默认仅监听本机回环**：Web 服务默认且仅绑定 `127.0.0.1`，不向局域网或公网暴露端口。
2. **明确的数据边界与严格离线硬开关 (`strict_offline`)**：
   - 纯本地直搜（SQLite FTS5 + 可选本地 ONNX 向量模型）完全在本机执行，不依赖且不调用任何外部大模型。
   - 当开启 `strict_offline = true` 时，后端代码层（`model_adapter.assert_network_allowed`）对单模型请求、连通性测试、本地模型探测及二段协作路由中的一切非 loopback 地址执行硬拦截。
   - 本机回环请求（`127.0.0.1` / `localhost` / `::1`）强制设置 `httpx` `trust_env=False`，防止系统代理误劫持本地推理服务。
3. **本地文件操作白名单**：
   - `/api/open_location` 与 `/api/open_file` 严格校验目标路径（解析软链后）必须位于已配置的知识源目录或上传目录内，越权与 `..` 路径穿越统一返回 `HTTP 403`。
   - `/api/upload` 强制后缀白名单、文件名清洗、单文件体积上限与重名自动重命名。
4. **前端 DOM XSS 防护与零外网 CDN**：
   - 离线内置 `marked.min.js` 与 `sanitizer.js`，对 Markdown 与动态文本执行白名单标签/URL 消毒，拦截 `<script>`、`<iframe>`、`<svg>`、`on*` 事件与 `javascript:` 协议。
5. **本地 MCP Server 最小权限原则**：
   - `mcp_server.py` 仅通过 stdio 通信，仅查询当前数据目录内已入库的 SQLite 索引与本地便签表；绝不读取 `config.ini` 中的 API Key，绝不按任意磁盘路径读取未入库文件。
   - `GET /api/mcp/config` 仅返回脱敏后的本地启动命令与目录路径，不包含任何密钥。
6. **压缩包防炸弹**：`.xmind` 解析器对压缩条目设置单条目解压上限与递归节点数上限。

## 二、安全漏洞反馈

如果你发现任何安全问题（例如路径穿越、XSS 绕过、离线守卫失效或敏感信息泄露）：

- **请勿在公开 Issue 中直接贴出可利用载荷或个人密钥**；
- 请通过维护者私密安全渠道（或 GitHub Security Advisories，待公开仓库启用后）提交复现步骤、影响版本与建议修复方案；
- 我们将在核实后尽快发布修复补丁并记录于 `CHANGELOG.md`。
