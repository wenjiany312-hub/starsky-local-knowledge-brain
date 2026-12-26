"""模型适配层、数据边界检测、严格离线防出境守卫与 SSE 流式解析。

支持三类清晰模式：
- local: 本地小模型（Ollama / LM Studio / 自定义本机端点，允许空 api_key）
- cloud_cn: 国产云端 API（DeepSeek / 阿里云百炼 / Kimi / 智谱 / MiniMax / 硅基流动）
- cloud_global: 其他/海外云端 API（OpenAI / Gemini OpenAI-compat / 自定义端点）
"""
from __future__ import annotations

import ipaddress
import json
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
        "models_hint": ["qwen2.5:7b", "qwen2.5:3b", "deepseek-r1:7b", "llama3.2:3b"],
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
        "id": "local_custom",
        "mode": "local",
        "name": "自定义本机端点",
        "api_base": "http://127.0.0.1:8080/v1",
        "default_model": "local-model",
        "models_hint": ["local-model"],
        "requires_key": False,
        "note": "适用于 llama.cpp / vLLM / LocalAI 等本机服务",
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
        "note": "国内云端推理（仅在启用 AI 整理时发送命中片段）",
    },
    {
        "id": "dashscope",
        "mode": "cloud_cn",
        "name": "阿里云百炼 (DashScope)",
        "api_base": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "default_model": "qwen-plus",
        "models_hint": ["qwen-plus", "qwen-turbo", "qwen-max", "qwq-plus"],
        "requires_key": True,
        "note": "阿里云通义千问 OpenAI 兼容接口",
    },
    {
        "id": "moonshot",
        "mode": "cloud_cn",
        "name": "Kimi (Moonshot)",
        "api_base": "https://api.moonshot.cn/v1",
        "default_model": "moonshot-v1-8k",
        "models_hint": ["moonshot-v1-8k", "moonshot-v1-32k", "kimi-k2-0711-preview"],
        "requires_key": True,
        "note": "月之暗面长文本模型",
    },
    {
        "id": "zhipu",
        "mode": "cloud_cn",
        "name": "智谱 BigModel (GLM)",
        "api_base": "https://open.bigmodel.cn/api/paas/v4",
        "default_model": "glm-4-flash",
        "models_hint": ["glm-4-flash", "glm-4-plus", "glm-z1-flash"],
        "requires_key": True,
        "note": "智谱清言开放平台 v4 接口",
    },
    {
        "id": "minimax",
        "mode": "cloud_cn",
        "name": "MiniMax",
        "api_base": "https://api.minimax.chat/v1",
        "default_model": "MiniMax-Text-01",
        "models_hint": ["MiniMax-Text-01", "abab6.5s-chat"],
        "requires_key": True,
        "note": "MiniMax 开放平台 OpenAI 兼容接口",
    },
    {
        "id": "siliconflow",
        "mode": "cloud_cn",
        "name": "硅基流动 (SiliconFlow)",
        "api_base": "https://api.siliconflow.cn/v1",
        "default_model": "Qwen/Qwen2.5-7B-Instruct",
        "models_hint": ["Qwen/Qwen2.5-7B-Instruct", "deepseek-ai/DeepSeek-V3", "deepseek-ai/DeepSeek-R1"],
        "requires_key": True,
        "note": "国内多开源模型聚合平台",
    },
    # --- 海外/其他云端 API (cloud_global) ---
    {
        "id": "openai",
        "mode": "cloud_global",
        "name": "OpenAI",
        "api_base": "https://api.openai.com/v1",
        "default_model": "gpt-4o-mini",
        "models_hint": ["gpt-4o-mini", "gpt-4o", "o3-mini"],
        "requires_key": True,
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
        "note": "任意 OpenAI 协议兼容端点",
    },
]

PRESET_MAP: Dict[str, Dict[str, Any]] = {p["id"]: p for p in MODEL_PRESETS}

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
    "custom": {
        "id": "custom",
        "name": "自定义系统提示词",
        "prompt": "",
    },
}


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
    """智能规范化 Chat Completions 接口 URL。

    正确处理：
    - 裸域名: https://api.deepseek.com -> https://api.deepseek.com/v1/chat/completions
    - /v1: http://127.0.0.1:11434/v1 -> http://127.0.0.1:11434/v1/chat/completions
    - /compatible-mode/v1 -> .../compatible-mode/v1/chat/completions
    - /api/paas/v4 -> .../api/paas/v4/chat/completions
    - /v1beta/openai -> .../v1beta/openai/chat/completions
    - 已带 /chat/completions -> 原样返回
    """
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


def assert_network_allowed(url: str, strict_offline: bool) -> None:
    """严格离线模式下代码层硬拦截一切非 loopback 请求。"""
    if strict_offline and not is_loopback_url(url):
        raise StrictOfflineBlockedError(
            f"已开启「严格离线防出境模式」，已拦截向非本机地址 ({url}) 发起的请求。"
            "如需使用云端模型，请在设置中关闭严格离线开关，或切换至本机 Ollama / LM Studio。"
        )


def build_httpx_client(url: str, timeout_sec: float = 90.0, is_local: bool = False) -> httpx.Client:
    """构造 httpx 客户端：loopback 强制绕过系统代理，并设置自适应超时。"""
    loopback = is_loopback_url(url)
    effective_read = max(float(timeout_sec), 180.0) if (loopback or is_local) else max(float(timeout_sec), 30.0)
    timeout = httpx.Timeout(connect=10.0 if loopback else 15.0, read=effective_read, write=30.0, pool=10.0)
    # 关键修复：对本机回环地址强制 trust_env=False，防止 HTTP_PROXY/HTTPS_PROXY 误劫持本地 Ollama / LM Studio
    return httpx.Client(trust_env=not loopback, timeout=timeout)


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
            for d in ("deepseek.com", "aliyuncs.com", "moonshot.cn", "bigmodel.cn", "minimax.chat", "siliconflow.cn")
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
        elif "deepseek.com" in lower_base:
            provider = "deepseek"
        elif "aliyuncs.com" in lower_base:
            provider = "dashscope"
        elif "moonshot.cn" in lower_base:
            provider = "moonshot"
        elif "bigmodel.cn" in lower_base:
            provider = "zhipu"
        elif "minimax.chat" in lower_base:
            provider = "minimax"
        elif "siliconflow.cn" in lower_base:
            provider = "siliconflow"
        elif "generativelanguage.googleapis.com" in lower_base:
            provider = "gemini"
        elif "openai.com" in lower_base:
            provider = "openai"
        else:
            provider = "local_custom" if mode == "local" else "global_custom"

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

    return {
        "level": "cloud_global",
        "color": "orange",
        "label": "海外/外部云端",
        "short_label": "海外云端",
        "strict_offline": False,
        "is_loopback": loopback,
        "detail": "本地直搜完全离线；点击 AI 整理时命中片段将发往外部/海外云端，请注意数据合规。",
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
        "timeout_sec": s["timeout_sec"],
        "boundary": compute_data_boundary(s),
        "presets": MODEL_PRESETS,
        "prompt_presets": list(PROMPT_PRESETS.values()),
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
    timeout_sec = float(payload.get("timeout_sec", current["timeout_sec"]) or 90.0)
    timeout_sec = max(10.0, min(timeout_sec, 600.0))

    # API Key 处理：若前端未修改（传 None 或 "__KEEP__"），保留原 Key；传空字符串则清空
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
            "timeout_sec": str(int(timeout_sec)),
        },
    )
    return get_public_model_config(config_io.load_config(cfg_path))


def get_effective_system_prompt(settings: Dict[str, Any]) -> str:
    preset_id = settings.get("prompt_preset", "general")
    if preset_id == "custom":
        custom = (settings.get("custom_system_prompt") or "").strip()
        if custom:
            return custom
    return PROMPT_PRESETS.get(preset_id, PROMPT_PRESETS["general"])["prompt"]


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
        # 部分本机 OpenAI 兼容服务（如 Ollama/vLLM）允许无鉴权或任意 Bearer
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
                # 检查尾部是否可能是 <think> 的不完整前缀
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
            # 某些非标准错误响应直接返回 JSON 行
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

    payload = {
        "model": settings.get("model_name") or "qwen2.5:7b",
        "messages": messages,
        "temperature": temperature,
        "stream": True,
    }

    own_client = client is None
    if own_client:
        client = build_httpx_client(
            chat_url,
            timeout_sec=float(settings.get("timeout_sec", 90.0)),
            is_local=(settings.get("mode") == "local"),
        )

    try:
        with client.stream("POST", chat_url, headers=headers, json=payload) as resp:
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
                yield {
                    "type": "error",
                    "message": f"模型接口返回 HTTP {resp.status_code}：{detail}",
                }
                return

            had_error = False
            for ev in parse_sse_lines(resp.iter_lines()):
                if ev.get("type") == "error":
                    had_error = True
                yield ev
            if not had_error:
                yield {"type": "done"}
    except httpx.ConnectError as e:
        if settings.get("mode") == "local":
            yield {
                "type": "error",
                "message": f"无法连接本机模型服务 ({chat_url})，请确认 Ollama / LM Studio 已启动。详情：{e}",
            }
        else:
            yield {"type": "error", "message": f"模型网络连接失败 ({chat_url})：{e}"}
    except httpx.TimeoutException as e:
        yield {"type": "error", "message": f"模型响应超时，请稍后重试或适当调大超时时间：{e}"}
    except Exception as e:
        yield {"type": "error", "message": f"大模型调用异常：{e}"}
    finally:
        if own_client and client is not None:
            client.close()


def discover_local_models(
    api_base: str,
    strict_offline: bool = False,
    client: Optional[httpx.Client] = None,
) -> Dict[str, Any]:
    """探测本机 /v1/models（兼容 OpenAI 与 Ollama 格式）。"""
    models_url = normalize_models_url(api_base)
    assert_network_allowed(models_url, strict_offline)

    own_client = client is None
    if own_client:
        client = build_httpx_client(models_url, timeout_sec=8.0, is_local=True)

    t0 = time.perf_counter()
    try:
        resp = client.get(models_url)
        latency_ms = round((time.perf_counter() - t0) * 1000, 1)
        if resp.status_code >= 400:
            return {
                "ok": False,
                "url": models_url,
                "models": [],
                "latency_ms": latency_ms,
                "message": f"探测失败 (HTTP {resp.status_code})",
            }
        data = resp.json()
        models: List[str] = []
        if isinstance(data, dict):
            if isinstance(data.get("data"), list):
                for item in data["data"]:
                    if isinstance(item, dict) and item.get("id"):
                        models.append(str(item["id"]))
            elif isinstance(data.get("models"), list):
                for item in data["models"]:
                    if isinstance(item, dict):
                        mid = item.get("name") or item.get("model") or item.get("id")
                        if mid:
                            models.append(str(mid))
        return {
            "ok": True,
            "url": models_url,
            "models": sorted(set(models)),
            "latency_ms": latency_ms,
            "message": f"探测到 {len(models)} 个可用模型" if models else "端点在线，但未返回模型列表",
        }
    except Exception as e:
        return {
            "ok": False,
            "url": models_url,
            "models": [],
            "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
            "message": f"无法连接本机模型端点 ({models_url})：{e}",
        }
    finally:
        if own_client and client is not None:
            client.close()


def test_connection(
    settings: Dict[str, Any],
    client: Optional[httpx.Client] = None,
) -> Dict[str, Any]:
    """测试模型端点连通性（校验配置、严格离线与真实握手）。"""
    t0 = time.perf_counter()
    try:
        chat_url, headers = validate_for_request(settings)
    except (StrictOfflineBlockedError, ModelConfigError) as e:
        return {"ok": False, "message": str(e), "latency_ms": 0.0}

    own_client = client is None
    if own_client:
        client = build_httpx_client(
            chat_url,
            timeout_sec=min(float(settings.get("timeout_sec", 30.0)), 30.0),
            is_local=(settings.get("mode") == "local"),
        )

    try:
        payload = {
            "model": settings.get("model_name") or "qwen2.5:7b",
            "messages": [{"role": "user", "content": "Reply with OK"}],
            "max_tokens": 8,
            "stream": False,
        }
        resp = client.post(chat_url, headers=headers, json=payload)
        latency_ms = round((time.perf_counter() - t0) * 1000, 1)
        if resp.status_code >= 400:
            detail = resp.text[:300]
            try:
                j = resp.json()
                if isinstance(j, dict) and j.get("error"):
                    eobj = j["error"]
                    detail = eobj.get("message", detail) if isinstance(eobj, dict) else str(eobj)
            except Exception:
                pass
            return {
                "ok": False,
                "url": chat_url,
                "status_code": resp.status_code,
                "latency_ms": latency_ms,
                "message": f"连接被拒绝 (HTTP {resp.status_code})：{detail}",
            }
        return {
            "ok": True,
            "url": chat_url,
            "status_code": resp.status_code,
            "latency_ms": latency_ms,
            "message": f"连接成功！模型 {settings.get('model_name')} 响应正常（耗时 {latency_ms} ms）。",
        }
    except Exception as e:
        return {
            "ok": False,
            "url": chat_url,
            "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
            "message": f"连接测试失败：{e}",
        }
    finally:
        if own_client and client is not None:
            client.close()
