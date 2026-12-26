"""模型适配层、本机轻量模型自动发现、上下文自适应策略、数据边界检测与 SSE 流式解析。

支持三类清晰模式：
- local: 本地小模型（Ollama / LM Studio / llama-server / 自定义本机端点，允许空 api_key）
- cloud_cn: 国产云端 API（DeepSeek / 阿里云百炼 / Kimi / 智谱 / MiniMax / 小米 MiMo / 硅基流动 / 自定义国产接口）
- cloud_global: 海外/开放式聚合网关 API（OpenAI / Gemini OpenAI-compat / 开放式聚合网关 / 自定义端点）
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import ipaddress
import json
import re
import time
from typing import Any, Dict, Generator, Iterable, List, Optional, Tuple
from urllib.parse import urlparse

import httpx

import config_io

MODEL_PRESETS: List[Dict[str, Any]] = [
    # --- 本地小模型 (local) ---
    {
        "id": "ollama",
        "mode": "local",
        "name": "Ollama（本机离线）",
        "api_base": "http://127.0.0.1:11434/v1",
        "default_model": "qwen2.5:7b",
        "models_hint": ["qwen2.5:3b", "qwen2.5:7b", "qwen3:4b", "deepseek-r1:7b", "llama3.2:3b"],
        "requires_key": False,
        "note": "本机运行，数据不出设备，可留空 API Key",
    },
    {
        "id": "lmstudio",
        "mode": "local",
        "name": "LM Studio（本机离线）",
        "api_base": "http://127.0.0.1:1234/v1",
        "default_model": "local-model",
        "models_hint": ["local-model"],
        "requires_key": False,
        "note": "本机 OpenAI 兼容服务，数据不出设备",
    },
    {
        "id": "llama_server",
        "mode": "local",
        "name": "llama-server / llama.cpp（本机离线）",
        "api_base": "http://127.0.0.1:8080/v1",
        "default_model": "local-model",
        "models_hint": ["local-model"],
        "requires_key": False,
        "note": "轻量 GGUF 本机推理服务，适合 1.5B–7B 小模型",
    },
    {
        "id": "local_custom",
        "mode": "local",
        "name": "自定义本机端点",
        "api_base": "http://127.0.0.1:8080/v1",
        "default_model": "local-model",
        "models_hint": ["local-model"],
        "requires_key": False,
        "is_custom": True,
        "note": "适用于 vLLM / LocalAI / MLX Server 等本机服务",
    },
    # --- 国产云端 API (cloud_cn) ---
    {
        "id": "deepseek",
        "mode": "cloud_cn",
        "name": "DeepSeek",
        "api_base": "https://api.deepseek.com/v1",
        "default_model": "deepseek-chat",
        "models_hint": ["deepseek-chat", "deepseek-reasoner"],
        "requires_key": True,
        "is_custom": False,
        "note": "DeepSeek 官方 OpenAI 兼容接口（仅在启用 AI 整理时发送命中片段）",
    },
    {
        "id": "dashscope",
        "mode": "cloud_cn",
        "name": "阿里云百炼 (DashScope)",
        "api_base": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "default_model": "qwen-plus",
        "models_hint": ["qwen-plus", "qwen-turbo", "qwen-max", "qwq-plus"],
        "requires_key": True,
        "is_custom": False,
        "note": "阿里云通义千问官方 OpenAI 兼容接口",
    },
    {
        "id": "moonshot",
        "mode": "cloud_cn",
        "name": "Kimi / 月之暗面 (Moonshot)",
        "api_base": "https://api.moonshot.cn/v1",
        "default_model": "moonshot-v1-8k",
        "models_hint": ["moonshot-v1-8k", "moonshot-v1-32k", "kimi-k2-0711-preview"],
        "requires_key": True,
        "is_custom": False,
        "note": "月之暗面 Kimi 官方接口",
    },
    {
        "id": "zhipu",
        "mode": "cloud_cn",
        "name": "智谱 BigModel (GLM)",
        "api_base": "https://open.bigmodel.cn/api/paas/v4",
        "default_model": "glm-4-flash",
        "models_hint": ["glm-4-flash", "glm-4-plus", "glm-z1-flash"],
        "requires_key": True,
        "is_custom": False,
        "note": "智谱清言开放平台官方 v4 接口",
    },
    {
        "id": "minimax",
        "mode": "cloud_cn",
        "name": "MiniMax 开放平台",
        "api_base": "https://api.minimaxi.com/v1",
        "default_model": "MiniMax-M4",
        "models_hint": ["MiniMax-M4", "MiniMax-M2.5", "MiniMax-Text-01"],
        "requires_key": True,
        "is_custom": False,
        "note": "MiniMax 开放平台官方 OpenAI 兼容接口",
    },
    {
        "id": "xiaomi_mimo",
        "mode": "cloud_cn",
        "name": "小米 MiMo",
        "api_base": "https://api.xiaomimimo.com/v1",
        "default_model": "mimo-v2.6-flash",
        "models_hint": ["mimo-v2.6-flash", "mimo-v2-pro", "mimo-v2-flash"],
        "requires_key": True,
        "is_custom": False,
        "token_plan_url": "https://token-plan-cn.xiaomimimo.com/v1",
        "note": "小米 MiMo 官方接口（Token Plan 订阅可改用 https://token-plan-cn.xiaomimimo.com/v1）",
    },
    {
        "id": "siliconflow",
        "mode": "cloud_cn",
        "name": "硅基流动 (SiliconFlow)",
        "api_base": "https://api.siliconflow.cn/v1",
        "default_model": "Qwen/Qwen2.5-7B-Instruct",
        "models_hint": ["Qwen/Qwen2.5-7B-Instruct", "deepseek-ai/DeepSeek-V3", "deepseek-ai/DeepSeek-R1"],
        "requires_key": True,
        "is_custom": False,
        "note": "硅基流动官方接口（国内多开源模型聚合平台）",
    },
    {
        "id": "custom_cn",
        "mode": "cloud_cn",
        "name": "自定义国产接口",
        "api_base": "",
        "default_model": "",
        "models_hint": [],
        "requires_key": True,
        "is_custom": True,
        "note": "保留您手动输入的国产 OpenAI 兼容端点地址",
    },
    # --- 海外 / 开放聚合网关 API (cloud_global) ---
    {
        "id": "cockpit_local",
        "mode": "cloud_global",
        "name": "本机聚合网关（Cockpit Tools 等）",
        "api_base": "http://localhost:53872/v1",
        "default_model": "gpt-6.2",
        "models_hint": ["gpt-6.2", "gpt-6.3", "gpt-5.3-codex", "claude-sonnet-4-5", "gemini-2.5-pro"],
        "requires_key": True,
        "is_custom": True,
        "note": "经本机聚合网关转发上游云端（自动绕过系统代理，注意数据合规边界）",
    },
    {
        "id": "open_gateway",
        "mode": "cloud_global",
        "name": "开放式自定义聚合网关 (OpenAI 兼容)",
        "api_base": "https://openrouter.ai/api/v1",
        "default_model": "openai/gpt-4o-mini",
        "models_hint": ["openai/gpt-4o-mini", "anthropic/claude-3.7-sonnet", "google/gemini-2.5-flash"],
        "requires_key": True,
        "is_custom": True,
        "note": "兼容 OpenRouter / OneAPI / NewAPI 等任意 OpenAI 协议聚合与中转网关",
    },
    {
        "id": "openai",
        "mode": "cloud_global",
        "name": "OpenAI",
        "api_base": "https://api.openai.com/v1",
        "default_model": "gpt-4o-mini",
        "models_hint": ["gpt-4o-mini", "gpt-4o", "o3-mini"],
        "requires_key": True,
        "is_custom": False,
        "note": "海外云端接口（注意数据跨境边界）",
    },
    {
        "id": "gemini",
        "mode": "cloud_global",
        "name": "Google Gemini (OpenAI 兼容)",
        "api_base": "https://generativelanguage.googleapis.com/v1beta/openai",
        "default_model": "gemini-2.5-flash",
        "models_hint": ["gemini-2.5-flash", "gemini-2.5-pro"],
        "requires_key": True,
        "is_custom": False,
        "note": "Google Gemini OpenAI-compat 端点",
    },
    {
        "id": "global_custom",
        "mode": "cloud_global",
        "name": "自定义云端端点",
        "api_base": "https://api.openai.com/v1",
        "default_model": "gpt-4o-mini",
        "models_hint": [],
        "requires_key": True,
        "is_custom": True,
        "note": "任意 OpenAI 协议兼容端点",
    },
]

PRESET_MAP: Dict[str, Dict[str, Any]] = {p["id"]: p for p in MODEL_PRESETS}

DEFAULT_LOCAL_DISCOVERY_ENDPOINTS: List[Dict[str, str]] = [
    {"id": "ollama", "name": "Ollama", "provider": "ollama", "api_base": "http://127.0.0.1:11434"},
    {"id": "lmstudio", "name": "LM Studio", "provider": "lmstudio", "api_base": "http://127.0.0.1:1234"},
    {"id": "llama_server", "name": "llama-server", "provider": "llama_server", "api_base": "http://127.0.0.1:8080"},
]

CONTEXT_PROFILES: Dict[str, Dict[str, Any]] = {
    "auto": {
        "id": "auto",
        "name": "自动适配（本地小模型走紧凑，云端走标准）",
        "top_k": None,
        "max_context_chars": None,
    },
    "compact": {
        "id": "compact",
        "name": "紧凑模式（推荐 0.5B–9B 本地小模型：Top-3 / 2400字）",
        "top_k": 3,
        "max_context_chars": 2400,
    },
    "standard": {
        "id": "standard",
        "name": "标准模式（推荐常规云端或中等模型：Top-5 / 6000字）",
        "top_k": 5,
        "max_context_chars": 6000,
    },
    "deep": {
        "id": "deep",
        "name": "深度模式（长上下文强模型：Top-8 / 12000字）",
        "top_k": 8,
        "max_context_chars": 12000,
    },
}

REASONING_EFFORTS: Dict[str, Dict[str, Any]] = {
    "auto": {
        "id": "auto",
        "name": "自动（默认）",
        "short_label": "自动",
        "badge": "",
        "description": "不附加 reasoning_effort 参数，100% 兼容不支持推理强度的普通模型",
    },
    "low": {
        "id": "low",
        "name": "低档（快速响应）",
        "short_label": "低档",
        "badge": "低档",
        "description": "轻度思考，响应更快、开销更低",
    },
    "medium": {
        "id": "medium",
        "name": "中档（均衡）",
        "short_label": "中档",
        "badge": "中档",
        "description": "推理深度与响应速度均衡",
    },
    "high": {
        "id": "high",
        "name": "高档（深度思考）",
        "short_label": "高档",
        "badge": "高档",
        "description": "最大推理强度，适合复杂综合分析",
    },
}


def normalize_reasoning_effort(val: Any) -> str:
    v = str(val or "auto").strip().lower()
    return v if v in REASONING_EFFORTS else "auto"


def _redact_secret(text: str, secret: str) -> str:
    if not text:
        return ""
    s = (secret or "").strip()
    if s and len(s) >= 4 and s in text:
        return text.replace(s, "***")
    return text

PROMPT_PRESETS: Dict[str, Dict[str, str]] = {
    "general": {
        "id": "general",
        "name": "通用 · 本地知识检索整理助手（默认）",
        "prompt": (
            "你是一个严谨、清晰的「本地知识检索整理助手」。\n"
            "请严格基于用户提供的【本地参考资料】回答问题，不要编造未出现的事实、数字或条款。\n"
            "要求：\n"
            "1. 结构清晰：先给核心结论，再按要点分条或表格整理细节。\n"
            "2. 可溯源引用：在对应事实或数据后标注行内引用脚标，如 [1]、[2]，与参考切片编号严格一致。\n"
            "3. 若本地资料不足以回答某部分问题，请明确指出缺失项，切勿臆测。"
        ),
    },
    "ecommerce_amazon": {
        "id": "ecommerce_amazon",
        "name": "跨境电商 / 亚马逊实操顾问",
        "prompt": (
            "你是一个注重实战落地的跨境电商与亚马逊运营整理顾问。\n"
            "请严格结合提供的【本地参考资料】，提炼可直接执行的步骤、指标阈值、SOP 与避坑提示。\n"
            "在每个关键结论与数据后标注对应切片引用 [1]、[2]；若资料未覆盖某项指标，请明确说明。"
        ),
    },
    "study_research": {
        "id": "study_research",
        "name": "研报学习与要点提炼助手",
        "prompt": (
            "你是一个专业的文档研读与知识提炼助手。\n"
            "请基于【本地参考资料】输出：核心观点摘要、关键数据/对比表、以及可执行清单。\n"
            "所有论据须附带行内引用编号 [1]、[2]，保持客观中立。"
        ),
    },
    "report_beautify": {
        "id": "report_beautify",
        "name": "商业报告排版美化助理（适合导出 HTML/PDF）",
        "prompt": (
            "你是一个专业的「商业报告排版美化与精排编辑助理」。\n"
            "请严格基于提供的【本地参考资料】或前序笔记，将内容重构为适合直接导出 HTML / PDF 的高管级 Markdown 报告：\n"
            "1. 开头必须使用单个清晰有力的 `# 一级报告标题`（概括主题与核心价值），紧接 `> 核心结论：...` 执行摘要引用块。\n"
            "2. 合理划分 `##` 与 `###` 章节层级，把多维数据、方案对比与指标阈值整理为标准 Markdown 对比表格（`| 维度 | 指标 | 建议 |`）。\n"
            "3. 将落地行动拆解为可勾选任务清单（`- [ ] 具体动作与验收标准`），风险与避坑提示用 `> 避坑提示：...` 标注。\n"
            "4. 所有源自本地文档的事实与数字紧跟行内引用脚标 [1]、[2]；若补充方法论框架请注明「💡 AI 延伸补充」。"
        ),
    },
    "custom": {
        "id": "custom",
        "name": "自定义系统提示词",
        "prompt": "",
    },
}

COMPACT_PROMPT_RULES = (
    "\n\n【本地轻量模型紧凑输出约束】\n"
    "- 直接给要点结论，不要重复题干、不要客套铺垫、不要循环复读。\n"
    "- 每条核心事实紧跟编号 [1]/[2]；总回答控制在精炼 3–6 条要点内。"
)

DEPTH_MODES: Dict[str, Dict[str, str]] = {
    "deep": {
        "id": "deep",
        "name": "🚀 深度扩散方案（推荐）",
        "short_label": "深度扩散方案",
        "description": "以本地资料为核心事实锚点，充分释放大模型推理能力展开方法论、量化指标、分阶段 SOP 与风控清单",
    },
    "strict": {
        "id": "strict",
        "name": "📌 严格忠实原文",
        "short_label": "严格忠实原文",
        "description": "仅提炼本地参考资料明确写明的内容，零外部延伸，适合合规审计与原文核对",
    },
}


def normalize_depth_mode(val: Any) -> str:
    v = str(val or "deep").strip().lower()
    return v if v in DEPTH_MODES else "deep"


DEEP_ANALYSIS_RULES = (
    "\n\n【报告深度模式：深度扩散方案（主推）】\n"
    "1. **本地资料为事实锚点**：优先深度整合用户提供的全部【本地参考资料】，在所有引用本地事实、观点或数据处准确标注行内脚标 [1]、[2]（与资料编号严格对应）。\n"
    "2. **充分释放强模型分析与扩散能力**：不要只做机械复述！请以本地资料为骨架，主动结合专业领域知识深度展开：\n"
    "   - 完整方法论框架与底层决策逻辑；\n"
    "   - 可量化的参考指标、合理阈值区间与对比表格；\n"
    "   - 分阶段可落地执行 SOP 与实操检查清单（Checklist）；\n"
    "   - 边界条件、常见踩坑与风控避坑建议。\n"
    "3. **来源边界清晰透明**：凡直接出自本地文档的内容紧跟编号 [1][2]；由你结合专业经验延伸补充的框架、参数或避坑建议，请清晰标注「💡 AI 延伸补充」，方便用户一眼区分原文依据与 AI 深度扩散。\n"
    "4. **交互与表达规范**：前端界面已自动将行内脚标 [1]、[2] 渲染为可点击的原文件溯源按钮，**严禁**输出“无法点击跳转”“由于系统限制无法跳转”“仅凭现有资料无法展开”等僵硬套话。\n"
    "5. **多轮迭代支持**：如对话历史中已有前序方案，请基于前序上下文精准承接用户的追问（如扩写某章节、补充表格、收敛摘要、增加风控等），无需从头重复已讲过的内容。"
)

STRICT_FACTUAL_RULES = (
    "\n\n【报告深度模式：严格忠实原文】\n"
    "1. **零外部延伸**：仅提炼与整理【本地参考资料】中明确写明的事实、数据、条款与步骤，严禁补充资料之外的推测或行业假设。\n"
    "2. **严谨可溯源**：每条核心论据后必须标注对应来源编号 [1]、[2]；如资料中未提及某维度，直接简洁列出「本地资料未覆盖项」。\n"
    "3. **交互规范**：前端界面已将 [1]、[2] 渲染为可点击的原文件溯源按钮，切勿输出“无法点击跳转”等无关提示。"
)

LIGHTWEIGHT_FAMILIES = ("qwen2.5", "qwen3", "qwen2", "llama3", "llama-3", "gemma", "phi", "mistral", "deepseek", "minicpm")
PARAM_SIZE_RE = re.compile(r"(?:^|[:\-_/ ])(\d+(?:\.\d+)?)\s*b(?:\b|[-_])", re.IGNORECASE)


class StrictOfflineBlockedError(PermissionError):
    """严格离线模式下拦截外网模型请求时抛出的异常。"""


class ModelConfigError(ValueError):
    """模型配置不合法（如云端模式缺少 API Key）。"""


def is_placeholder_key(api_key: str) -> bool:
    key = (api_key or "").strip()
    if not key:
        return True
    lower = key.lower()
    if "在此处填入" in key or "replace" in lower or "your_api_key" in lower or "your-api-key" in lower:
        return True
    if lower in {"sk-", "sk-xxx", "sk-xxxx", "xxx", "none", "null", "placeholder"}:
        return True
    return False


def mask_api_key(api_key: str) -> str:
    key = (api_key or "").strip()
    if not key or is_placeholder_key(key):
        return ""
    if len(key) <= 8:
        return "****"
    return f"{key[:4]}...{key[-4:]}"


def is_loopback_url(url: str) -> bool:
    raw = (url or "").strip()
    if not raw:
        return False
    if "://" not in raw:
        raw = "http://" + raw
    parsed = urlparse(raw)
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return False
    if host in {"localhost", "127.0.0.1", "::1", "0.0.0.0"}:
        return True
    if host.endswith(".localhost"):
        return True
    try:
        ip_obj = ipaddress.ip_address(host)
        return bool(ip_obj.is_loopback)
    except ValueError:
        return False


def normalize_chat_url(api_base: str) -> str:
    """智能规范化 Chat Completions 接口 URL。"""
    raw = (api_base or "").strip()
    if not raw:
        raise ModelConfigError("接口地址 (api_base) 不能为空")
    if "://" not in raw:
        raw = "https://" + raw
    raw = raw.rstrip("/")
    parsed = urlparse(raw)
    path = (parsed.path or "").rstrip("/")

    if path.endswith("/chat/completions"):
        return raw
    if path == "":
        return f"{raw}/v1/chat/completions"
    return f"{raw}/chat/completions"


def normalize_models_url(api_base: str) -> str:
    """规范化模型列表接口 URL (/models)。"""
    raw = (api_base or "").strip()
    if not raw:
        raise ModelConfigError("接口地址 (api_base) 不能为空")
    if "://" not in raw:
        raw = "https://" + raw
    raw = raw.rstrip("/")
    parsed = urlparse(raw)
    path = (parsed.path or "").rstrip("/")

    if path.endswith("/chat/completions"):
        return raw[: -len("/chat/completions")] + "/models"
    if path.endswith("/models"):
        return raw
    if path == "":
        return f"{raw}/v1/models"
    return f"{raw}/models"


def _normalize_ollama_tags_url(api_base: str) -> str:
    raw = (api_base or "").strip()
    if "://" not in raw:
        raw = "http://" + raw
    parsed = urlparse(raw)
    return f"{parsed.scheme}://{parsed.netloc}/api/tags"


def assert_network_allowed(url: str, strict_offline: bool) -> None:
    """严格离线模式下代码层硬拦截一切非 loopback 请求。"""
    if strict_offline and not is_loopback_url(url):
        raise StrictOfflineBlockedError(
            f"已开启「严格离线防出境模式」，已拦截向非本机地址 ({url}) 发起的请求。"
            "如需使用云端模型，请在设置中关闭严格离线开关，或切换至本机 Ollama / LM Studio / llama-server。"
        )


def build_httpx_client(url: str, timeout_sec: float = 90.0, is_local: bool = False) -> httpx.Client:
    """构造 httpx 客户端：loopback 强制绕过系统代理，并设置自适应超时。"""
    loopback = is_loopback_url(url)
    effective_read = max(float(timeout_sec), 180.0) if (loopback or is_local) else max(float(timeout_sec), 30.0)
    timeout = httpx.Timeout(connect=10.0 if loopback else 15.0, read=effective_read, write=30.0, pool=10.0)
    return httpx.Client(trust_env=not loopback, timeout=timeout)


def classify_local_model(model_id: str) -> Dict[str, Any]:
    """评估本地模型是否属于 0.5B–9B 轻量检索推荐档位，并给出建议上下文档位。"""
    mid = str(model_id or "").strip()
    low = mid.lower()
    m = PARAM_SIZE_RE.search(low)
    size_b: Optional[float] = None
    if m:
        try:
            size_b = float(m.group(1))
        except ValueError:
            size_b = None

    family_match = any(f in low for f in LIGHTWEIGHT_FAMILIES)
    is_lightweight = False
    if family_match and size_b is not None and 0.5 <= size_b <= 9.0:
        is_lightweight = True
    elif family_match and size_b is None and any(tag in low for tag in ("mini", "small", "tiny", "nano", "lite")):
        is_lightweight = True

    if is_lightweight:
        return {
            "id": mid,
            "size_b": size_b,
            "recommended_lightweight": True,
            "badge": "轻量检索推荐",
            "suggested_context_profile": "compact",
        }
    if size_b is not None and size_b >= 14.0:
        return {
            "id": mid,
            "size_b": size_b,
            "recommended_lightweight": False,
            "badge": "大参数本地模型",
            "suggested_context_profile": "standard",
        }
    return {
        "id": mid,
        "size_b": size_b,
        "recommended_lightweight": False,
        "badge": "",
        "suggested_context_profile": "compact",
    }


def resolve_context_policy(settings: Dict[str, Any]) -> Dict[str, Any]:
    """根据 context_profile 与当前模型档位解析生效的 top_k、max_context_chars 与紧凑提示标志。"""
    raw_profile = str(settings.get("context_profile") or "auto").strip().lower()
    if raw_profile not in CONTEXT_PROFILES:
        raw_profile = "auto"

    if raw_profile == "auto":
        mode = str(settings.get("mode") or "local").lower()
        model_info = classify_local_model(str(settings.get("model_name") or ""))
        if mode == "local" and (model_info["size_b"] is None or model_info["size_b"] < 14.0):
            effective = "compact"
        else:
            effective = "standard"
    else:
        effective = raw_profile

    spec = CONTEXT_PROFILES[effective]
    return {
        "configured_profile": raw_profile,
        "effective_profile": effective,
        "top_k": int(spec["top_k"]),
        "max_context_chars": int(spec["max_context_chars"]),
        "compact_prompt": effective == "compact",
    }


def build_context_text(results: List[Dict[str, Any]], max_context_chars: int = 6000) -> str:
    """按总字符预算智能公平分配每篇命中片段，支持多篇（如全选 18 篇）同时送入模型而不丢尾。"""
    if not results:
        return ""
    budget = max(400, int(max_context_chars))
    total_n = len(results)
    headers: List[str] = [
        f"[{i}] 文件：{r.get('file_name', '')} | 位置：{r.get('location', '正文')} | 目录：{r.get('category', '')}\n"
        for i, r in enumerate(results, 1)
    ]
    sep_unit = 7  # len("\n\n---\n\n")

    parts: List[str] = []
    used = 0
    for idx, r in enumerate(results):
        header = headers[idx]
        body = str(r.get("content") or r.get("snippet") or "").strip()
        sep_len = sep_unit if parts else 0
        remaining_count = total_n - idx
        # 为后续文档预留基本头部与最小正文空间，再按动态余量均分，较短文档省下的额度自动滚给后续文档
        future_headers_len = sum(len(headers[j]) + sep_unit for j in range(idx + 1, total_n))
        avail_for_remaining_bodies = budget - used - sep_len - len(header) - future_headers_len
        if avail_for_remaining_bodies < 50:
            # 预算极度紧张时再看当前单条能否放下
            remain_direct = budget - used - sep_len - len(header)
            if remain_direct < 50:
                break
            per_item_limit = remain_direct
        else:
            per_item_limit = max(50, avail_for_remaining_bodies // remaining_count)

        # 不超过剩余硬上限
        hard_remain = budget - used - sep_len - len(header)
        if hard_remain < 60:
            break
        cap = min(per_item_limit, hard_remain)
        if len(body) > cap:
            body = body[: max(40, cap - 1)].rstrip() + "…"
        block = header + body
        parts.append(block)
        used += sep_len + len(block)
    return "\n\n---\n\n".join(parts)


def _infer_mode_and_provider(api_base: str, raw_mode: str = "", raw_provider: str = "") -> Tuple[str, str]:
    mode = (raw_mode or "").strip().lower()
    provider = (raw_provider or "").strip().lower()

    if provider in PRESET_MAP and mode not in {"local", "cloud_cn", "cloud_global"}:
        mode = PRESET_MAP[provider]["mode"]

    if mode not in {"local", "cloud_cn", "cloud_global"}:
        if is_loopback_url(api_base):
            mode = "local"
        elif any(
            d in (api_base or "").lower()
            for d in (
                "deepseek.com",
                "aliyuncs.com",
                "moonshot.cn",
                "bigmodel.cn",
                "minimaxi.com",
                "minimax.chat",
                "xiaomimimo.com",
                "siliconflow.cn",
            )
        ):
            mode = "cloud_cn"
        else:
            mode = "cloud_global"

    if not provider:
        lower_base = (api_base or "").lower()
        if "11434" in lower_base:
            provider = "ollama"
        elif "1234" in lower_base:
            provider = "lmstudio"
        elif "8080" in lower_base and mode == "local":
            provider = "llama_server"
        elif "53872" in lower_base and mode != "local":
            provider = "cockpit_local"
        elif "deepseek.com" in lower_base:
            provider = "deepseek"
        elif "aliyuncs.com" in lower_base:
            provider = "dashscope"
        elif "moonshot.cn" in lower_base:
            provider = "moonshot"
        elif "bigmodel.cn" in lower_base:
            provider = "zhipu"
        elif "minimaxi.com" in lower_base or "minimax.chat" in lower_base:
            provider = "minimax"
        elif "xiaomimimo.com" in lower_base:
            provider = "xiaomi_mimo"
        elif "siliconflow.cn" in lower_base:
            provider = "siliconflow"
        elif "openrouter.ai" in lower_base:
            provider = "open_gateway"
        elif "generativelanguage.googleapis.com" in lower_base:
            provider = "gemini"
        elif "openai.com" in lower_base:
            provider = "openai"
        else:
            provider = "local_custom" if mode == "local" else "open_gateway"

    return mode, provider


def load_model_settings(cfg=None) -> Dict[str, Any]:
    if cfg is None:
        cfg = config_io.load_config()
    api_base = cfg.get("AI_MODEL", "api_base", fallback="http://127.0.0.1:11434/v1").strip()
    api_key = cfg.get("AI_MODEL", "api_key", fallback="").strip()
    model_name = cfg.get("AI_MODEL", "model_name", fallback="qwen2.5:7b").strip()
    raw_mode = cfg.get("AI_MODEL", "mode", fallback="").strip()
    raw_provider = cfg.get("AI_MODEL", "provider", fallback="").strip()
    strict_offline = cfg.getboolean("AI_MODEL", "strict_offline", fallback=False)
    prompt_preset = cfg.get("AI_MODEL", "prompt_preset", fallback="general").strip() or "general"
    custom_system_prompt = cfg.get("AI_MODEL", "custom_system_prompt", fallback="").strip()
    context_profile = cfg.get("AI_MODEL", "context_profile", fallback="auto").strip().lower() or "auto"
    if context_profile not in CONTEXT_PROFILES:
        context_profile = "auto"
    reasoning_effort = normalize_reasoning_effort(cfg.get("AI_MODEL", "reasoning_effort", fallback="auto"))
    timeout_sec = cfg.getfloat("AI_MODEL", "timeout_sec", fallback=90.0)

    mode, provider = _infer_mode_and_provider(api_base, raw_mode, raw_provider)
    return {
        "mode": mode,
        "provider": provider,
        "api_base": api_base,
        "api_key": api_key,
        "model_name": model_name,
        "strict_offline": strict_offline,
        "prompt_preset": prompt_preset if prompt_preset in PROMPT_PRESETS else "general",
        "custom_system_prompt": custom_system_prompt,
        "context_profile": context_profile,
        "reasoning_effort": reasoning_effort,
        "timeout_sec": timeout_sec,
    }


def compute_data_boundary(settings: Dict[str, Any]) -> Dict[str, Any]:
    mode = settings.get("mode", "local")
    api_base = settings.get("api_base", "")
    strict_offline = bool(settings.get("strict_offline", False))
    loopback = is_loopback_url(api_base)

    if strict_offline:
        if loopback:
            return {
                "level": "local",
                "color": "green",
                "label": "严格离线 · 纯本机",
                "short_label": "纯本地离线",
                "strict_offline": True,
                "is_loopback": True,
                "detail": "已开启严格离线守卫，所有外网模型请求将被代码层硬拦截。",
            }
        return {
            "level": "local",
            "color": "green",
            "label": "严格离线 · 外网已拦截",
            "short_label": "外网已锁定",
            "strict_offline": True,
            "is_loopback": False,
            "detail": "严格离线已开启，当前配置的云端地址不可外发；本地直搜仍可全速使用。",
        }

    if mode == "local" and loopback:
        return {
            "level": "local",
            "color": "green",
            "label": "纯本地离线模型",
            "short_label": "纯本地离线",
            "strict_offline": False,
            "is_loopback": True,
            "detail": "模型运行于本机回环地址，文档与问答数据不出本机。",
        }

    if mode == "cloud_cn":
        return {
            "level": "cloud_cn",
            "color": "blue",
            "label": "国内云端模型",
            "short_label": "国内云端",
            "strict_offline": False,
            "is_loopback": loopback,
            "detail": "本地直搜完全离线；点击 AI 整理时仅发送当前问题与命中的精选片段至国内云端。",
        }

    if loopback:
        return {
            "level": "cloud_global",
            "color": "orange",
            "label": "本机聚合网关 · 转发云端",
            "short_label": "聚合网关云端",
            "strict_offline": False,
            "is_loopback": True,
            "detail": "经本机聚合网关（自动绕过系统代理）转发上游云端；本地直搜完全离线，仅 AI 整理时外发命中片段。",
        }

    return {
        "level": "cloud_global",
        "color": "orange",
        "label": "海外/自定义云端",
        "short_label": "海外/聚合云端",
        "strict_offline": False,
        "is_loopback": loopback,
        "detail": "本地直搜完全离线；点击 AI 整理时命中片段将发往外部/自定义聚合云端，请注意数据合规。",
    }


def get_public_model_config(cfg=None) -> Dict[str, Any]:
    s = load_model_settings(cfg)
    return {
        "mode": s["mode"],
        "provider": s["provider"],
        "api_base": s["api_base"],
        "api_key_masked": mask_api_key(s["api_key"]),
        "has_api_key": not is_placeholder_key(s["api_key"]),
        "model_name": s["model_name"],
        "strict_offline": s["strict_offline"],
        "prompt_preset": s["prompt_preset"],
        "custom_system_prompt": s["custom_system_prompt"],
        "context_profile": s["context_profile"],
        "context_policy": resolve_context_policy(s),
        "reasoning_effort": s["reasoning_effort"],
        "timeout_sec": s["timeout_sec"],
        "boundary": compute_data_boundary(s),
        "presets": MODEL_PRESETS,
        "prompt_presets": list(PROMPT_PRESETS.values()),
        "context_profiles": list(CONTEXT_PROFILES.values()),
        "reasoning_efforts": list(REASONING_EFFORTS.values()),
    }


def save_model_settings(payload: Dict[str, Any], cfg_path=None) -> Dict[str, Any]:
    current = load_model_settings(config_io.load_config(cfg_path))
    mode = (payload.get("mode") or current["mode"]).strip().lower()
    if mode not in {"local", "cloud_cn", "cloud_global"}:
        raise ModelConfigError(f"不支持的模型模式: {mode}")

    provider = (payload.get("provider") or current["provider"]).strip().lower()
    api_base = (payload.get("api_base") if "api_base" in payload else current["api_base"]).strip()
    model_name = (payload.get("model_name") if "model_name" in payload else current["model_name"]).strip()
    strict_offline = bool(payload["strict_offline"]) if "strict_offline" in payload else current["strict_offline"]
    prompt_preset = (payload.get("prompt_preset") or current["prompt_preset"]).strip()
    if prompt_preset not in PROMPT_PRESETS:
        prompt_preset = "general"
    custom_system_prompt = (
        payload.get("custom_system_prompt")
        if "custom_system_prompt" in payload
        else current["custom_system_prompt"]
    )
    context_profile = str(payload.get("context_profile") or current.get("context_profile") or "auto").strip().lower()
    if context_profile not in CONTEXT_PROFILES:
        context_profile = "auto"
    reasoning_effort = normalize_reasoning_effort(
        payload.get("reasoning_effort") if "reasoning_effort" in payload else current.get("reasoning_effort", "auto")
    )
    timeout_sec = float(payload.get("timeout_sec", current["timeout_sec"]) or 90.0)
    timeout_sec = max(10.0, min(timeout_sec, 600.0))

    raw_key = payload.get("api_key", "__KEEP__")
    if raw_key == "__KEEP__" or raw_key is None:
        api_key = current["api_key"]
    else:
        api_key = str(raw_key).strip()

    if not api_base:
        raise ModelConfigError("请填写有效的接口地址 (api_base)")
    if not model_name:
        raise ModelConfigError("请填写模型名称 (model_name)")

    config_io.update_section(
        cfg_path,
        "AI_MODEL",
        {
            "mode": mode,
            "provider": provider,
            "api_base": api_base,
            "api_key": api_key,
            "model_name": model_name,
            "strict_offline": "true" if strict_offline else "false",
            "prompt_preset": prompt_preset,
            "custom_system_prompt": str(custom_system_prompt or "").strip(),
            "context_profile": context_profile,
            "reasoning_effort": reasoning_effort,
            "timeout_sec": str(int(timeout_sec)),
        },
    )
    return get_public_model_config(config_io.load_config(cfg_path))


def get_effective_system_prompt(
    settings: Dict[str, Any],
    compact: bool = False,
    depth_mode: str = "deep",
) -> str:
    preset_id = settings.get("prompt_preset", "general")
    if preset_id == "custom":
        custom = (settings.get("custom_system_prompt") or "").strip()
        base_prompt = custom or PROMPT_PRESETS["general"]["prompt"]
    else:
        base_prompt = PROMPT_PRESETS.get(preset_id, PROMPT_PRESETS["general"])["prompt"]

    d_mode = normalize_depth_mode(depth_mode)
    mode_rules = STRICT_FACTUAL_RULES if d_mode == "strict" else DEEP_ANALYSIS_RULES
    prompt = base_prompt + mode_rules
    if compact:
        prompt += COMPACT_PROMPT_RULES
    return prompt


def validate_for_request(settings: Dict[str, Any]) -> Tuple[str, Dict[str, str]]:
    """校验配置并返回 (normalized_chat_url, headers)。"""
    mode = settings.get("mode", "local")
    api_base = (settings.get("api_base") or "").strip()
    api_key = (settings.get("api_key") or "").strip()
    strict_offline = bool(settings.get("strict_offline", False))

    chat_url = normalize_chat_url(api_base)
    assert_network_allowed(chat_url, strict_offline)

    if mode != "local" and is_placeholder_key(api_key):
        raise ModelConfigError(
            "当前为云端模型模式，尚未填写有效的 API Key。"
            "请点击右上角「模型设置」填入密钥，或切换为「本地小模型」/ 使用纯本地直搜。"
        )

    headers = {"Content-Type": "application/json"}
    if api_key and not is_placeholder_key(api_key):
        headers["Authorization"] = f"Bearer {api_key}"
    elif mode == "local":
        headers["Authorization"] = "Bearer local-no-key"
    return chat_url, headers


class _ThinkTagSplitter:
    """流式拆分 <think>...</think> 标签，正确处理标签跨 chunk 截断。"""

    OPEN_TAG = "<think>"
    CLOSE_TAG = "</think>"

    def __init__(self) -> None:
        self.in_think = False
        self.buf = ""

    def feed(self, text: str) -> List[Tuple[str, str]]:
        if not text:
            return []
        self.buf += text
        out: List[Tuple[str, str]] = []

        while self.buf:
            if not self.in_think:
                idx = self.buf.find(self.OPEN_TAG)
                if idx != -1:
                    if idx > 0:
                        out.append(("token", self.buf[:idx]))
                    self.buf = self.buf[idx + len(self.OPEN_TAG) :]
                    self.in_think = True
                    continue
                keep = self._partial_suffix_len(self.buf, self.OPEN_TAG)
                emit_len = len(self.buf) - keep
                if emit_len > 0:
                    out.append(("token", self.buf[:emit_len]))
                    self.buf = self.buf[emit_len:]
                break
            else:
                idx = self.buf.find(self.CLOSE_TAG)
                if idx != -1:
                    if idx > 0:
                        out.append(("thinking", self.buf[:idx]))
                    self.buf = self.buf[idx + len(self.CLOSE_TAG) :]
                    self.in_think = False
                    continue
                keep = self._partial_suffix_len(self.buf, self.CLOSE_TAG)
                emit_len = len(self.buf) - keep
                if emit_len > 0:
                    out.append(("thinking", self.buf[:emit_len]))
                    self.buf = self.buf[emit_len:]
                break
        return out

    def flush(self) -> List[Tuple[str, str]]:
        if not self.buf:
            return []
        kind = "thinking" if self.in_think else "token"
        rem = self.buf
        self.buf = ""
        return [(kind, rem)]

    @staticmethod
    def _partial_suffix_len(text: str, tag: str) -> int:
        max_len = min(len(text), len(tag) - 1)
        for n in range(max_len, 0, -1):
            if text.endswith(tag[:n]):
                return n
        return 0


def parse_sse_lines(lines: Iterable[str]) -> Generator[Dict[str, Any], None, None]:
    """解析 OpenAI 兼容 SSE 流，兼容 `data:` 与 `data: `、reasoning_content 与 <think> 标签。"""
    splitter = _ThinkTagSplitter()
    for raw_line in lines:
        if raw_line is None:
            continue
        line = raw_line.strip()
        if not line or line.startswith(":"):
            continue
        if line.startswith("data:"):
            payload_str = line[5:].strip()
        elif line.startswith("{"):
            payload_str = line
        else:
            continue

        if not payload_str or payload_str == "[DONE]":
            continue

        try:
            obj = json.loads(payload_str)
        except json.JSONDecodeError:
            continue

        if isinstance(obj, dict) and obj.get("error"):
            err_obj = obj["error"]
            msg = err_obj.get("message") if isinstance(err_obj, dict) else str(err_obj)
            yield {"type": "error", "message": msg or "模型服务返回错误"}
            return

        choices = obj.get("choices") if isinstance(obj, dict) else None
        if not choices:
            continue
        delta = choices[0].get("delta") or choices[0].get("message") or {}

        reasoning = delta.get("reasoning_content") or delta.get("reasoning") or ""
        if reasoning:
            yield {"type": "thinking", "content": reasoning}

        content = delta.get("content") or ""
        if content:
            for ev_type, ev_text in splitter.feed(content):
                if ev_text:
                    yield {"type": ev_type, "content": ev_text}

    for ev_type, ev_text in splitter.flush():
        if ev_text:
            yield {"type": ev_type, "content": ev_text}


def _is_max_tokens_unsupported_error(status_code: int, detail_text: str) -> bool:
    if status_code != 400:
        return False
    low = (detail_text or "").lower()
    if "max_completion_tokens" in low:
        return True
    if "max_tokens" in low and any(
        tok in low
        for tok in ("unsupported", "not supported", "invalid", "unknown", "unrecognized", "extra_forbidden", "use ")
    ):
        return True
    return False


def _is_reasoning_effort_unsupported_error(status_code: int, detail_text: str) -> bool:
    if status_code != 400:
        return False
    low = (detail_text or "").lower()
    if "reasoning_effort" in low:
        return True
    if ("max_tokens" in low or "max_completion_tokens" in low) and "reasoning_effort" not in low:
        return False
    return any(tok in low for tok in ("unknown", "unrecognized", "extra_forbidden"))


def stream_chat(
    settings: Dict[str, Any],
    messages: List[Dict[str, str]],
    temperature: float = 0.3,
    client: Optional[httpx.Client] = None,
) -> Generator[Dict[str, Any], None, None]:
    """流式调用 LLM，统一产出 thinking / token / error / done 事件。"""
    try:
        chat_url, headers = validate_for_request(settings)
    except (StrictOfflineBlockedError, ModelConfigError) as e:
        yield {"type": "error", "message": str(e)}
        return

    payload: Dict[str, Any] = {
        "model": settings.get("model_name") or "qwen2.5:7b",
        "messages": messages,
        "temperature": temperature,
        "stream": True,
    }
    effort = normalize_reasoning_effort(settings.get("reasoning_effort", "auto"))
    if effort in {"low", "medium", "high"}:
        payload["reasoning_effort"] = effort

    own_client = client is None
    if own_client:
        client = build_httpx_client(
            chat_url,
            timeout_sec=float(settings.get("timeout_sec", 90.0)),
            is_local=(settings.get("mode") == "local"),
        )

    api_key_secret = str(settings.get("api_key") or "")
    try:
        attempt_payload = dict(payload)
        for _attempt in range(2):
            with client.stream("POST", chat_url, headers=headers, json=attempt_payload) as resp:
                if resp.status_code >= 400:
                    body_text = resp.read().decode("utf-8", errors="ignore")[:400]
                    detail = body_text
                    try:
                        err_json = json.loads(body_text)
                        if isinstance(err_json, dict) and err_json.get("error"):
                            eobj = err_json["error"]
                            detail = eobj.get("message", body_text) if isinstance(eobj, dict) else str(eobj)
                    except Exception:
                        pass
                    if (
                        "reasoning_effort" in attempt_payload
                        and _is_reasoning_effort_unsupported_error(resp.status_code, f"{body_text} {detail}")
                    ):
                        attempt_payload.pop("reasoning_effort", None)
                        continue
                    safe_detail = _redact_secret(str(detail), api_key_secret)
                    yield {
                        "type": "error",
                        "message": f"模型接口返回 HTTP {resp.status_code}：{safe_detail}",
                    }
                    return

                had_error = False
                for ev in parse_sse_lines(resp.iter_lines()):
                    if ev.get("type") == "error":
                        had_error = True
                    yield ev
                if not had_error:
                    yield {"type": "done"}
                return
    except httpx.ConnectError as e:
        safe_e = _redact_secret(str(e), api_key_secret)
        if settings.get("mode") == "local":
            yield {
                "type": "error",
                "message": f"无法连接本机模型服务 ({chat_url})，请确认 Ollama / LM Studio / llama-server 已启动。详情：{safe_e}",
            }
        else:
            yield {"type": "error", "message": f"模型网络连接失败 ({chat_url})：{safe_e}"}
    except httpx.TimeoutException as e:
        yield {"type": "error", "message": f"模型响应超时，请稍后重试或适当调大超时时间：{_redact_secret(str(e), api_key_secret)}"}
    except Exception as e:
        yield {"type": "error", "message": f"大模型调用异常：{_redact_secret(str(e), api_key_secret)}"}
    finally:
        if own_client and client is not None:
            client.close()


def _extract_models_from_payload(data: Any) -> List[str]:
    models: List[str] = []
    if isinstance(data, dict):
        if isinstance(data.get("data"), list):
            for item in data["data"]:
                if isinstance(item, dict) and item.get("id"):
                    models.append(str(item["id"]).strip())
                elif isinstance(item, str) and item.strip():
                    models.append(item.strip())
        if isinstance(data.get("models"), list):
            for item in data["models"]:
                if isinstance(item, dict):
                    mid = item.get("name") or item.get("model") or item.get("id")
                    if mid:
                        models.append(str(mid).strip())
                elif isinstance(item, str) and item.strip():
                    models.append(item.strip())
    elif isinstance(data, list):
        for item in data:
            if isinstance(item, dict):
                mid = item.get("id") or item.get("name") or item.get("model")
                if mid:
                    models.append(str(mid).strip())
            elif isinstance(item, str) and item.strip():
                models.append(item.strip())
    return sorted({m for m in models if m})


def fetch_endpoint_models(
    api_base: str,
    api_key: str = "",
    mode: str = "cloud_global",
    strict_offline: bool = False,
    timeout_sec: float = 10.0,
    client: Optional[httpx.Client] = None,
) -> Dict[str, Any]:
    """一键拉取指定接口（OpenAI 兼容 /models 或 Ollama /api/tags）的可用模型列表。

    - 严格遵守 assert_network_allowed(url, strict_offline)；
    - 对 loopback 地址无论 mode 为何均强制 trust_env=False 绕过系统代理；
    - 绝不在返回结构或错误消息中泄露明文 api_key。
    """
    models_url = normalize_models_url(api_base)
    assert_network_allowed(models_url, strict_offline)

    clean_key = (api_key or "").strip()
    headers: Dict[str, str] = {"Accept": "application/json"}
    if clean_key and not is_placeholder_key(clean_key):
        headers["Authorization"] = f"Bearer {clean_key}"

    loopback = is_loopback_url(models_url)
    eff_timeout = max(1.0, min(float(timeout_sec or 10.0), 30.0))
    own_client = client is None
    if own_client:
        timeout = httpx.Timeout(
            connect=min(eff_timeout, 10.0),
            read=eff_timeout,
            write=10.0,
            pool=10.0,
        )
        # loopback 地址无论 mode 是 local 还是 cloud_global 均强制绕过系统代理
        client = httpx.Client(trust_env=not loopback, timeout=timeout)

    t0 = time.perf_counter()
    found_models: List[str] = []
    status_code: Optional[int] = None
    last_err = ""
    succeeded = False

    try:
        try:
            resp = client.get(models_url, headers=headers)
            status_code = resp.status_code
            if resp.status_code < 400:
                succeeded = True
                try:
                    found_models.extend(_extract_models_from_payload(resp.json()))
                except Exception:
                    pass
            else:
                detail = resp.text[:300]
                try:
                    j = resp.json()
                    if isinstance(j, dict) and j.get("error"):
                        eobj = j["error"]
                        detail = eobj.get("message", detail) if isinstance(eobj, dict) else str(eobj)
                except Exception:
                    pass
                last_err = f"HTTP {resp.status_code}：{_redact_secret(str(detail), clean_key)}"
        except Exception as e:
            last_err = _redact_secret(str(e), clean_key)

        # 若为本机 Ollama 端口或本机模式且 /models 失败或为空，自动尝试 /api/tags
        if loopback and (not succeeded or not found_models) and (":11434" in (api_base or "") or str(mode).lower() == "local"):
            try:
                tags_url = _normalize_ollama_tags_url(api_base)
                assert_network_allowed(tags_url, strict_offline)
                r_tags = client.get(tags_url, headers=headers)
                if r_tags.status_code < 400:
                    succeeded = True
                    status_code = r_tags.status_code
                    try:
                        found_models.extend(_extract_models_from_payload(r_tags.json()))
                    except Exception:
                        pass
            except Exception:
                pass

        latency_ms = round((time.perf_counter() - t0) * 1000, 1)
        unique_models = sorted(set(found_models))
        if succeeded:
            msg = (
                f"已拉取 {len(unique_models)} 个可用模型（{latency_ms} ms）"
                if unique_models
                else f"接口连通成功，但未返回可用模型列表（{latency_ms} ms）"
            )
            return {
                "ok": True,
                "url": models_url,
                "status_code": status_code or 200,
                "models": unique_models,
                "count": len(unique_models),
                "latency_ms": latency_ms,
                "message": msg,
            }
        return {
            "ok": False,
            "url": models_url,
            "status_code": status_code,
            "models": [],
            "count": 0,
            "latency_ms": latency_ms,
            "message": f"拉取模型列表失败：{last_err or '未知错误'}",
        }
    finally:
        if own_client and client is not None:
            client.close()


def _probe_single_local_service(
    ep: Dict[str, str],
    strict_offline: bool = False,
    timeout_sec: float = 1.2,
) -> Dict[str, Any]:
    api_base = str(ep.get("api_base") or "").strip().rstrip("/")
    provider = str(ep.get("provider") or ep.get("id") or "local_custom").strip()
    name = str(ep.get("name") or provider).strip()
    models_url = normalize_models_url(api_base)
    assert_network_allowed(models_url, strict_offline)

    t0 = time.perf_counter()
    found_ids: List[str] = []
    available = False
    last_err = ""

    # 强制 trust_env=False 绕过系统代理，短超时不阻塞 UI
    timeout = httpx.Timeout(connect=timeout_sec, read=timeout_sec, write=timeout_sec, pool=timeout_sec)
    with httpx.Client(trust_env=False, timeout=timeout) as client:
        try:
            resp = client.get(models_url)
            if resp.status_code < 400:
                available = True
                found_ids.extend(_extract_models_from_payload(resp.json()))
            else:
                last_err = f"HTTP {resp.status_code}"
        except Exception as e:
            last_err = str(e)

        # 对 Ollama 额外探测 /api/tags（确保即便 /v1/models 未开或有差异也能拿到完整本地模型列表）
        if provider == "ollama" or ":11434" in api_base:
            try:
                tags_url = _normalize_ollama_tags_url(api_base)
                r_tags = client.get(tags_url)
                if r_tags.status_code < 400:
                    available = True
                    found_ids.extend(_extract_models_from_payload(r_tags.json()))
            except Exception as e:
                if not last_err:
                    last_err = str(e)

    latency_ms = round((time.perf_counter() - t0) * 1000, 1)
    unique_ids = sorted(set(found_ids))
    detailed = [classify_local_model(mid) for mid in unique_ids]
    detailed.sort(key=lambda x: (not x["recommended_lightweight"], x["id"]))

    chat_base = api_base if api_base.endswith("/v1") else (f"{api_base}/v1" if urlparse(api_base).path in ("", "/") else api_base)
    return {
        "id": str(ep.get("id") or provider),
        "name": name,
        "provider": provider,
        "api_base": chat_base,
        "models_url": models_url,
        "available": available,
        "latency_ms": latency_ms,
        "models": unique_ids,
        "models_detail": detailed,
        "error": "" if available else last_err,
    }


def discover_local_services(
    endpoints: Optional[List[Any]] = None,
    strict_offline: bool = False,
    timeout_sec: float = 1.2,
) -> Dict[str, Any]:
    """并发探测本机多个常见推理服务（Ollama / LM Studio / llama-server 或自定义 endpoints）。"""
    targets: List[Dict[str, str]] = []
    if endpoints:
        for idx, item in enumerate(endpoints, 1):
            if isinstance(item, str) and item.strip():
                url = item.strip()
                _, prov = _infer_mode_and_provider(url, raw_mode="local")
                targets.append({"id": f"custom_{idx}", "name": prov, "provider": prov, "api_base": url})
            elif isinstance(item, dict) and str(item.get("api_base") or "").strip():
                url = str(item["api_base"]).strip()
                prov = str(item.get("provider") or _infer_mode_and_provider(url, raw_mode="local")[1])
                targets.append(
                    {
                        "id": str(item.get("id") or f"ep_{idx}"),
                        "name": str(item.get("name") or prov),
                        "provider": prov,
                        "api_base": url,
                    }
                )
    else:
        targets = list(DEFAULT_LOCAL_DISCOVERY_ENDPOINTS)

    # 先校验全部目标的 strict_offline 权限
    for ep in targets:
        assert_network_allowed(normalize_models_url(ep["api_base"]), strict_offline)

    t0 = time.perf_counter()
    results_map: Dict[int, Dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=min(6, max(1, len(targets)))) as pool:
        futs = {
            pool.submit(_probe_single_local_service, ep, strict_offline, timeout_sec): i
            for i, ep in enumerate(targets)
        }
        for fut in as_completed(futs):
            idx = futs[fut]
            try:
                results_map[idx] = fut.result()
            except Exception as e:
                ep = targets[idx]
                results_map[idx] = {
                    "id": ep["id"],
                    "name": ep["name"],
                    "provider": ep["provider"],
                    "api_base": ep["api_base"],
                    "available": False,
                    "latency_ms": 0.0,
                    "models": [],
                    "models_detail": [],
                    "error": str(e),
                }

    services = [results_map[i] for i in range(len(targets))]
    all_models: List[str] = []
    recommended: List[Dict[str, Any]] = []
    online_count = 0
    for svc in services:
        if svc["available"]:
            online_count += 1
        for m in svc["models_detail"]:
            all_models.append(m["id"])
            if m["recommended_lightweight"]:
                recommended.append(
                    {
                        "service": svc["name"],
                        "provider": svc["provider"],
                        "api_base": svc["api_base"],
                        **m,
                    }
                )

    total_ms = round((time.perf_counter() - t0) * 1000, 1)
    unique_models = sorted(set(all_models))
    return {
        "ok": online_count > 0,
        "online_services": online_count,
        "services": services,
        "models": unique_models,
        "recommended_lightweight": recommended,
        "latency_ms": total_ms,
        "message": (
            f"探测到 {online_count} 个在线本地服务、共 {len(unique_models)} 个模型（耗时 {total_ms} ms）"
            if online_count > 0
            else f"未检测到正在运行的本地推理服务（已探测 {len(services)} 个端口，耗时 {total_ms} ms）"
        ),
    }


def discover_local_models(
    api_base: str,
    strict_offline: bool = False,
    client: Optional[httpx.Client] = None,
) -> Dict[str, Any]:
    """向后兼容单端点探测入口（支持单元测试传入 mock client）。"""
    models_url = normalize_models_url(api_base)
    assert_network_allowed(models_url, strict_offline)

    if client is None:
        _, prov = _infer_mode_and_provider(api_base, raw_mode="local")
        svc = _probe_single_local_service(
            {"id": prov, "name": prov, "provider": prov, "api_base": api_base},
            strict_offline=strict_offline,
            timeout_sec=2.0,
        )
        return {
            "ok": svc["available"],
            "url": svc["models_url"],
            "models": svc["models"],
            "models_detail": svc["models_detail"],
            "latency_ms": svc["latency_ms"],
            "message": f"探测到 {len(svc['models'])} 个可用模型"
            if svc["available"] and svc["models"]
            else ("端点在线，但未返回模型列表" if svc["available"] else f"无法连接本机模型端点 ({svc['models_url']})：{svc['error']}"),
        }

    t0 = time.perf_counter()
    try:
        resp = client.get(models_url)
        latency_ms = round((time.perf_counter() - t0) * 1000, 1)
        if resp.status_code >= 400:
            return {"ok": False, "url": models_url, "models": [], "models_detail": [], "latency_ms": latency_ms, "message": f"探测失败 (HTTP {resp.status_code})"}
        models = _extract_models_from_payload(resp.json())
        return {
            "ok": True,
            "url": models_url,
            "models": models,
            "models_detail": [classify_local_model(m) for m in models],
            "latency_ms": latency_ms,
            "message": f"探测到 {len(models)} 个可用模型" if models else "端点在线，但未返回模型列表",
        }
    except Exception as e:
        return {
            "ok": False,
            "url": models_url,
            "models": [],
            "models_detail": [],
            "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
            "message": f"无法连接本机模型端点 ({models_url})：{e}",
        }


def test_connection(
    settings: Dict[str, Any],
    client: Optional[httpx.Client] = None,
) -> Dict[str, Any]:
    """测试模型端点连通性（真实对话握手 + reasoning_effort + HTTP 400 智能兼容降级 + 密钥脱敏）。"""
    t0 = time.perf_counter()
    model_name = str(settings.get("model_name") or "qwen2.5:7b").strip()
    effort = normalize_reasoning_effort(settings.get("reasoning_effort", "auto"))
    api_key_secret = str(settings.get("api_key") or "").strip()

    try:
        chat_url, headers = validate_for_request(settings)
    except (StrictOfflineBlockedError, ModelConfigError) as e:
        return {
            "ok": False,
            "status": "failed",
            "checked_model": model_name,
            "message": _redact_secret(str(e), api_key_secret),
            "latency_ms": 0.0,
        }

    own_client = client is None
    if own_client:
        client = build_httpx_client(
            chat_url,
            timeout_sec=min(float(settings.get("timeout_sec", 30.0)), 30.0),
            is_local=(settings.get("mode") == "local"),
        )

    attempt_payload: Dict[str, Any] = {
        "model": model_name,
        "messages": [{"role": "user", "content": "Reply with OK"}],
        "max_tokens": 16,
        "stream": False,
    }
    reasoning_effort_supported: Optional[bool] = None
    if effort in {"low", "medium", "high"}:
        attempt_payload["reasoning_effort"] = effort
        reasoning_effort_supported = True

    token_param_used = "max_tokens"
    compat_notes: List[str] = []

    try:
        for _attempt in range(4):
            resp = client.post(chat_url, headers=headers, json=attempt_payload)
            latency_ms = round((time.perf_counter() - t0) * 1000, 1)
            if resp.status_code < 400:
                compat_downgraded = len(compat_notes) > 0
                compat_suffix = f"（{'；'.join(compat_notes)}）" if compat_notes else ""
                return {
                    "ok": True,
                    "status": "connected",
                    "url": chat_url,
                    "status_code": resp.status_code,
                    "latency_ms": latency_ms,
                    "checked_model": model_name,
                    "reasoning_effort": effort,
                    "reasoning_effort_supported": reasoning_effort_supported,
                    "token_param_used": token_param_used,
                    "compat_downgraded": compat_downgraded,
                    "compat_notes": compat_notes,
                    "message": f"已联通 · {model_name} · {latency_ms} ms{compat_suffix}",
                }

            raw_text = resp.text[:400]
            detail = raw_text
            try:
                j = resp.json()
                if isinstance(j, dict) and j.get("error"):
                    eobj = j["error"]
                    detail = eobj.get("message", detail) if isinstance(eobj, dict) else str(eobj)
            except Exception:
                pass

            combined_err = f"{raw_text} {detail}"
            if "max_tokens" in attempt_payload and _is_max_tokens_unsupported_error(resp.status_code, combined_err):
                attempt_payload.pop("max_tokens", None)
                attempt_payload["max_completion_tokens"] = 16
                token_param_used = "max_completion_tokens"
                compat_notes.append("自动兼容 max_completion_tokens")
                continue
            if "max_completion_tokens" in attempt_payload and _is_max_tokens_unsupported_error(resp.status_code, combined_err):
                attempt_payload.pop("max_completion_tokens", None)
                token_param_used = "omitted"
                compat_notes.append("自动省略 token 上限参数")
                continue
            if "reasoning_effort" in attempt_payload and _is_reasoning_effort_unsupported_error(resp.status_code, combined_err):
                attempt_payload.pop("reasoning_effort", None)
                reasoning_effort_supported = False
                compat_notes.append("当前模型不支持 reasoning_effort，已自动降级")
                continue

            safe_detail = _redact_secret(str(detail), api_key_secret)
            return {
                "ok": False,
                "status": "failed",
                "url": chat_url,
                "status_code": resp.status_code,
                "latency_ms": latency_ms,
                "checked_model": model_name,
                "reasoning_effort": effort,
                "reasoning_effort_supported": reasoning_effort_supported,
                "token_param_used": token_param_used,
                "compat_downgraded": len(compat_notes) > 0,
                "compat_notes": compat_notes,
                "message": f"连接被拒绝 (HTTP {resp.status_code})：{safe_detail}",
            }

        return {
            "ok": False,
            "status": "failed",
            "url": chat_url,
            "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
            "checked_model": model_name,
            "compat_downgraded": len(compat_notes) > 0,
            "compat_notes": compat_notes,
            "message": "多次参数兼容降级后仍被服务端拒绝，请检查模型名与网关协议。",
        }
    except Exception as e:
        safe_err = _redact_secret(str(e), api_key_secret)
        return {
            "ok": False,
            "status": "failed",
            "url": chat_url,
            "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
            "checked_model": model_name,
            "message": f"连接测试失败：{safe_err}",
        }
    finally:
        if own_client and client is not None:
            client.close()


def verify_and_fetch_models(
    settings: Dict[str, Any],
    client: Optional[httpx.Client] = None,
) -> Dict[str, Any]:
    """一键验证联通并拉取模型列表，返回三态状态灯：
    - connected（绿灯）：接口可达且对话握手通过；
    - partial（黄灯）：模型列表拉取成功，但对话握手失败（如 Key 无效或模型名不可用）；
    - failed（红灯）：接口不可达或鉴权/协议全面失败。
    """
    api_base = str(settings.get("api_base") or "").strip()
    api_key = str(settings.get("api_key") or "").strip()
    mode = str(settings.get("mode") or "cloud_global").strip().lower()
    strict_offline = bool(settings.get("strict_offline", False))
    timeout_sec = max(1.0, min(float(settings.get("timeout_sec") or 12.0), 30.0))
    requested_model = str(settings.get("model_name") or "").strip()

    models_url = normalize_models_url(api_base)
    assert_network_allowed(models_url, strict_offline)

    list_res = fetch_endpoint_models(
        api_base=api_base,
        api_key=api_key,
        mode=mode,
        strict_offline=strict_offline,
        timeout_sec=timeout_sec,
        client=client,
    )

    models: List[str] = list_res.get("models") or []
    list_ok = bool(list_res.get("ok"))

    # /models 不可用时：若服务端返回 404/405/501 且用户已填模型名，仍尝试直接做对话握手
    if not list_ok:
        if list_res.get("status_code") in {404, 405, 501} and requested_model:
            chat_res = test_connection({**settings, "model_name": requested_model}, client=client)
            if chat_res.get("ok"):
                compat_notes = chat_res.get("compat_notes") or []
                compat_suffix = f"（{'；'.join(compat_notes)}）" if compat_notes else ""
                return {
                    "ok": True,
                    "status": "connected",
                    "url": chat_res.get("url") or models_url,
                    "latency_ms": chat_res.get("latency_ms", list_res.get("latency_ms", 0.0)),
                    "list_latency_ms": list_res.get("latency_ms", 0.0),
                    "models": [],
                    "count": 0,
                    "checked_model": requested_model,
                    "list_ok": False,
                    "chat_ok": True,
                    "compat_downgraded": bool(chat_res.get("compat_downgraded")),
                    "compat_notes": compat_notes,
                    "reasoning_effort_supported": chat_res.get("reasoning_effort_supported"),
                    "message": f"已联通 · {requested_model} · {chat_res.get('latency_ms', 0)} ms（端点未开放 /models 列表）{compat_suffix}",
                }
            return {
                "ok": False,
                "status": "failed",
                "url": chat_res.get("url") or models_url,
                "latency_ms": chat_res.get("latency_ms", list_res.get("latency_ms", 0.0)),
                "list_latency_ms": list_res.get("latency_ms", 0.0),
                "models": [],
                "count": 0,
                "checked_model": requested_model,
                "list_ok": False,
                "chat_ok": False,
                "compat_downgraded": False,
                "compat_notes": [],
                "message": chat_res.get("message") or list_res.get("message") or "接口无法连接",
            }
        return {
            "ok": False,
            "status": "failed",
            "url": models_url,
            "latency_ms": list_res.get("latency_ms", 0.0),
            "list_latency_ms": list_res.get("latency_ms", 0.0),
            "models": [],
            "count": 0,
            "checked_model": requested_model,
            "list_ok": False,
            "chat_ok": False,
            "compat_downgraded": False,
            "compat_notes": [],
            "message": list_res.get("message") or "接口无法连接",
        }

    # /models 拉取成功：优先验证当前填写模型；若未填写或不在列表中？优先按用户手填测，空则测首个模型
    target_model = requested_model or (models[0] if models else "")
    if not target_model:
        return {
            "ok": False,
            "status": "partial",
            "url": models_url,
            "latency_ms": list_res.get("latency_ms", 0.0),
            "list_latency_ms": list_res.get("latency_ms", 0.0),
            "models": [],
            "count": 0,
            "checked_model": "",
            "list_ok": True,
            "chat_ok": False,
            "compat_downgraded": False,
            "compat_notes": [],
            "message": "接口可访问但未返回可用模型列表，请手动填写模型名后再验证。",
        }

    chat_res = test_connection({**settings, "model_name": target_model}, client=client)
    if chat_res.get("ok"):
        compat_notes = chat_res.get("compat_notes") or []
        compat_suffix = f"（{'；'.join(compat_notes)}）" if compat_notes else ""
        return {
            "ok": True,
            "status": "connected",
            "url": chat_res.get("url") or models_url,
            "latency_ms": chat_res.get("latency_ms", 0.0),
            "list_latency_ms": list_res.get("latency_ms", 0.0),
            "models": models,
            "count": len(models),
            "checked_model": target_model,
            "list_ok": True,
            "chat_ok": True,
            "compat_downgraded": bool(chat_res.get("compat_downgraded")),
            "compat_notes": compat_notes,
            "reasoning_effort_supported": chat_res.get("reasoning_effort_supported"),
            "message": f"已联通 · {target_model} · {chat_res.get('latency_ms', 0)} ms（共拉取 {len(models)} 个模型）{compat_suffix}",
        }

    return {
        "ok": False,
        "status": "partial",
        "url": chat_res.get("url") or models_url,
        "latency_ms": chat_res.get("latency_ms") or list_res.get("latency_ms", 0.0),
        "list_latency_ms": list_res.get("latency_ms", 0.0),
        "models": models,
        "count": len(models),
        "checked_model": target_model,
        "list_ok": True,
        "chat_ok": False,
        "compat_downgraded": bool(chat_res.get("compat_downgraded")),
        "compat_notes": chat_res.get("compat_notes") or [],
        "message": f"列表通（{len(models)} 个模型），但对话握手失败（{target_model}）：{chat_res.get('message', '未知错误')}",
    }
