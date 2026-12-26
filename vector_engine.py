"""
星空本地知识大脑 · 通用便携向量引擎
"""
import os
# 自动配置国内 HuggingFace 镜像源，确保无梯环境下极速自动下载向量模型
os.environ.setdefault('HF_ENDPOINT', 'https://hf-mirror.com')
import sys
import time
import json
import configparser
import urllib.request
from pathlib import Path
import numpy as np
from fastembed import TextEmbedding

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(BASE_DIR, "config.ini")
DATA_DIR = os.path.join(BASE_DIR, "brain_data")
VECTORS_FILE = os.path.join(DATA_DIR, "vectors.npy")
DOCS_FILE = os.path.join(DATA_DIR, "documents.json")
MODEL_NAME = "BAAI/bge-small-zh-v1.5"
MODEL_CACHE_DIR = os.path.join(BASE_DIR, "models")

def load_config():
    config = configparser.ConfigParser()
    if os.path.exists(CONFIG_FILE):
        config.read(CONFIG_FILE, encoding="utf-8-sig")
    return config

def get_model_cache_dir():
    os.makedirs(MODEL_CACHE_DIR, exist_ok=True)
    return MODEL_CACHE_DIR

def load_embed_model():
    """载入向量模型；首次会下载约 90MB 到本目录 models/。"""
    cache_dir = get_model_cache_dir()
    try:
        return TextEmbedding(MODEL_NAME, cache_dir=cache_dir)
    except Exception as e:
        raise RuntimeError(
            "本地向量模型尚未就绪或下载失败。请保持网络畅通后，"
            "重新运行【1-一键安装环境(双击我).bat】完成模型预下载，"
            f"或再试一次建库。详情: {e}"
        ) from e

def is_placeholder_key(api_key: str) -> bool:
    key = (api_key or "").strip()
    if not key:
        return True
    return ("在此处填入" in key) or key in {"sk-", "sk-xxx", "your-api-key"}

class KnowledgeEngine:
    def __init__(self, auto_load=True):
        self.config = load_config()
        self.embed_model = None
        self.vectors = None
        self.documents = []
        self._last_loaded_mtime = 0
        if auto_load and os.path.exists(VECTORS_FILE) and os.path.exists(DOCS_FILE):
            self.load()

    def _ensure_model(self):
        if self.embed_model is None:
            print("[模型] 载入本地向量模型 (BAAI/bge-small-zh-v1.5)...")
            self.embed_model = load_embed_model()

    def load(self):
        try:
            if not os.path.exists(VECTORS_FILE) or not os.path.exists(DOCS_FILE):
                return
            self.vectors = np.load(VECTORS_FILE)
            with open(DOCS_FILE, "r", encoding="utf-8") as f:
                self.documents = json.load(f)
            self._last_loaded_mtime = os.path.getmtime(VECTORS_FILE)
            print(f"[OK] 知识库加载成功: {len(self.documents)} 条高价值切片已就绪！")
        except Exception as e:
            print(f"[WARN] 加载知识库失败: {e}")

    def _check_and_reload(self):
        if os.path.exists(VECTORS_FILE) and os.path.exists(DOCS_FILE):
            try:
                mtime = os.path.getmtime(VECTORS_FILE)
                if self.vectors is None or len(self.documents) == 0 or mtime > self._last_loaded_mtime:
                    self.load()
            except Exception:
                pass

    def search(self, query: str, top_k: int = 5):
        self._check_and_reload()
        if self.vectors is None or len(self.documents) == 0:
            return [], 0.0
        self._ensure_model()
        t0 = time.time()
        q_emb = list(self.embed_model.embed([query]))[0]
        q_vec = np.array(q_emb, dtype=np.float32)

        # 确保向量矩阵与切片列表长度严格对齐
        valid_len = min(len(self.vectors), len(self.documents))
        if valid_len == 0:
            return [], 0.0

        sub_vectors = self.vectors[:valid_len]
        # 余弦相似度
        v_norms = np.linalg.norm(sub_vectors, axis=1)
        q_norm = np.linalg.norm(q_vec)
        sims = np.dot(sub_vectors, q_vec) / (v_norms * q_norm + 1e-9)

        top_indices = np.argsort(sims)[::-1][:top_k]
        results = []
        for idx in top_indices:
            doc = self.documents[idx].copy()
            doc["score"] = round(float(sims[idx]), 4)
            results.append(doc)
        search_ms = (time.time() - t0) * 1000
        return results, search_ms

    def ask_stream(self, query: str, top_k: int = 5):
        self.config = load_config()
        cfg_top_k = self.config.getint("SYSTEM", "top_k", fallback=top_k)
        results, ms = self.search(query, top_k=cfg_top_k)

        # 1. 产出检索元数据
        citations = []
        for r in results[:4]:
            citations.append({
                "category": r.get("category", "实战研报"),
                "file_name": r.get("file_name", "未知文档"),
                "score": r.get("score", 0.0),
                "source": r.get("source", "")
            })
        yield json.dumps({"type": "meta", "search_ms": round(ms, 2), "citations": citations}) + "\n"

        if not results:
            yield json.dumps({"type": "token", "content": "本地知识库暂无匹配内容。请先在左侧关联资料文件夹或拖拽上传文件，再点击【立即全盘扫描入库】。"}) + "\n"
            yield json.dumps({"type": "done"}) + "\n"
            return

        # 2. 组装上下文
        c_parts = []
        for i, r in enumerate(results, 1):
            c_parts.append(f"【参考切片 {i}】来源：{r.get('category','')} - {r.get('file_name','')} (匹配度: {r.get('score',0)})\n{r.get('content','')}")
        ctx = "\n\n---\n\n".join(c_parts)

        # 3. 读取大模型配置
        api_base = self.config.get("AI_MODEL", "api_base", fallback="https://api.deepseek.com")
        api_key = self.config.get("AI_MODEL", "api_key", fallback="")
        model_name = self.config.get("AI_MODEL", "model_name", fallback="deepseek-chat")
        if is_placeholder_key(api_key):
            yield json.dumps({"type": "error", "message": "尚未填写有效的 API Key。请双击【2-编辑配置】，在 config.ini 的 api_key 处填入你自己的大模型密钥后保存。"}) + "\n"
            return

        # 智能补全 API 路由（兼容直接写 host、带 /v1 或已带完整 /chat/completions 的各类标准）
        api_url = api_base.strip().rstrip("/")
        if not api_url.endswith("/chat/completions"):
            api_url = f"{api_url}/chat/completions"

        system_prompt = (
            "你是一个拥有 10 年操盘经验的亚马逊实操操盘专家。\n"
            "请严格结合提供的【参考资料】，为卖家提供极其详尽、可直接落地的决策方案、实操步骤与踩坑警示。\n"
            "杜绝空洞套话，精准引用资料里的核心干货、数据阈值与实操打法；并在回答末尾附上所参考的核心文档出处。"
        )
        user_prompt = f"卖家提问：{query}\n\n【本地匹配实战资料】：\n{ctx}\n\n请针对该问题给出专业实操级别的深度解答："

        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        payload = {
            "model": model_name,
            "messages": [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_prompt}],
            "temperature": 0.3,
            "stream": True
        }

        req = urllib.request.Request(api_url, data=json.dumps(payload).encode("utf-8"), headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=90) as resp:
                for line in resp:
                    line_str = line.decode("utf-8").strip()
                    if line_str.startswith("data: ") and line_str != "data: [DONE]":
                        try:
                            chunk = json.loads(line_str[6:])
                            choices = chunk.get("choices")
                            if choices and len(choices) > 0:
                                delta = choices[0].get("delta", {})
                                content = delta.get("content") or ""
                                # 兼容深度思考模型的 reasoning_content 字段
                                if not content and "reasoning_content" in delta:
                                    content = delta.get("reasoning_content") or ""
                                if content:
                                    yield json.dumps({"type": "token", "content": content}) + "\n"
                        except Exception:
                            pass
            yield json.dumps({"type": "done"}) + "\n"
        except Exception as e:
            yield json.dumps({"type": "error", "message": f"大模型接口请求失败: {str(e)}。请检查 config.ini 中的 api_key 与 api_base 配置。"}) + "\n"
