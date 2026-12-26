# 第三方开源组件与许可证清单 (THIRD_PARTY_LICENSES)

本项目已完成依赖合规整改：**已彻底移除 `PyMuPDF` (`fitz`, AGPL-3.0)**，改为使用 `pypdfium2`（Apache-2.0 / BSD-3-Clause）与 `pypdf`（BSD-3-Clause）兜底解析 PDF；已移除未使用的直接依赖 `requests`，统一由 `httpx`（BSD-3-Clause）承担流式模型通信与代理隔离。

以下版本与许可证均在本地隔离 `.venv`（Python 3.12.14）实测核对，**不包含任何 GPL 或 AGPL 许可证依赖**。

## 1. Python 直接运行时依赖

| 组件名称 | 实测安装版本 | 许可证 | 用途说明 |
| :--- | :--- | :--- | :--- |
| `fastapi` | `0.168.5` | MIT | 本地 Web API 服务框架 |
| `uvicorn` | `0.58.0` | BSD-3-Clause | ASGI 本地服务运行时 |
| `httpx` | `0.29.0` | BSD-3-Clause | 模型流式通信、超时控制与 loopback 代理绕过 |
| `pypdfium2` | `5.16.0` | BSD-3-Clause / Apache-2.0 | PDF 文本与页码主解析引擎（PDFium 封装） |
| `pypdf` | `7.4.2` | BSD-3-Clause | PDF 兜底解析引擎 |
| `python-docx` | `1.2.0` | MIT | Word (`.docx`) 正文段落与表格提取 |
| `python-pptx` | `1.0.2` | MIT | PowerPoint (`.pptx`) 幻灯片正文、表格与演讲者备注提取 |
| `openpyxl` | `3.1.5` | MIT | Excel (`.xlsx`) 多 Sheet 读取与结构化表格导出 |
| `xlrd` | `2.0.2` | BSD | 老版本 Excel (`.xls`) 多 Sheet 读取 |
| `python-multipart` | `0.0.37` | Apache-2.0 | FastAPI 文件上传解析 |
| `numpy` | `2.5.5` | BSD-3-Clause (含 0BSD / MIT / Zlib / CC0-1.0) | 向量矩阵运算与原子持久化 |
| `fastembed` | `0.10.0` | Apache-2.0 | 可选本地离线语义向量推理引擎 |
| `onnxruntime` | `1.32.0` | MIT | 本地 ONNX CPU 向量模型推理运行时 |
| `pillow` | `13.0.0` | MIT-CMU | 跨平台高清图标源图与 Windows 多尺寸 `.ico` 生成 |

## 2. 前端内置本地组件（零外网 CDN）

| 文件 / 组件 | 版本 | 许可证 | 用途说明 |
| :--- | :--- | :--- | :--- |
| `marked.min.js` (`markedjs/marked`) | `15.0.12` | MIT | 本机离线 Markdown 渲染（Copyright (c) 2011-2025 Christopher Jeffrey） |
| `sanitizer.js` | 项目原创 | MIT | 本机离线白名单 HTML/URL DOM XSS 消毒器与安全高亮渲染 |

## 3. 主要间接运行时依赖与测试依赖（实测 `.venv` 核对）

| 组件名称 | 实测版本 | 许可证 |
| :--- | :--- | :--- |
| `starlette` | `1.11.2` | BSD-3-Clause |
| `pydantic` / `pydantic-core` | `2.14.4` / `2.50.5` | MIT |
| `anyio` | `4.16.0` | MIT |
| `h11` | `0.16.0` | MIT |
| `httpcore` / `httpcore2` / `httpx2` | `1.0.9` / `2.18.2` / `2.18.2` | BSD-3-Clause |
| `click` | `8.5.1` | BSD-3-Clause |
| `lxml` | `6.2.1` | BSD-3-Clause |
| `et-xmlfile` | `2.0.0` | MIT |
| `xlsxwriter` *(由 `python-pptx` 间接引入)* | `3.3.7` | BSD-2-Clause |
| `huggingface-hub` / `hf-xet` | `2.8.0` / `1.8.2` | Apache-2.0 |
| `tokenizers` | `0.23.3` | Apache-2.0 |
| `py-rust-stemmers` | `0.1.8` | MIT |
| `pillow` | `13.0.0` | MIT-CMU |
| `protobuf` | `7.37.1` | BSD-3-Clause |
| `flatbuffers` | `26.12.11` | Apache-2.0 |
| `pyyaml` | `6.0.5` | MIT |
| `loguru` | `0.8.0` | MIT |
| `mmh3` | `5.3.2` | MIT |
| `filelock` | `4.7.0` | MIT |
| `fsspec` | `2026.9.0` | BSD-3-Clause |
| `tqdm` | `4.70.2` | MPL-2.0 AND MIT |
| `certifi` | `2026.11.20` | MPL-2.0 |
| `requests` *(由 `fastembed`/`huggingface-hub` 间接引入)* | `2.34.2` | Apache-2.0 |
| `urllib3` / `idna` / `charset-normalizer` / `truststore` | `2.8.1` / `3.22` / `3.5.3` / `0.10.5` | MIT / BSD-3-Clause |
| `typing-extensions` | `4.16.0` | PSF-2.0 |
| `pytest` / `pytest-asyncio` *(仅开发测试)* | `9.2.0` / `1.5.0` | MIT / Apache-2.0 |

> 说明：若启用可选语义向量模型 `BAAI/bge-small-zh-v1.5`，该模型权重由北京智源人工智能研究院以 MIT 许可证发布，用户按需下载至本地 `models/` 目录。
