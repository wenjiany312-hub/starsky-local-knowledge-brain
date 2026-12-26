"""首次安装时预下载本地向量模型到用户数据目录 models/，便于后续纯离线语义混合检索。"""
from __future__ import annotations

import os
import sys

os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from app_paths import get_model_cache_dir
from vector_engine import load_embed_model


def main() -> int:
    cache_dir = get_model_cache_dir()
    print("=" * 65)
    print("正在预下载本地向量模型 BAAI/bge-small-zh-v1.5")
    print("大约 90MB，仅第一次需要网络；缓存目录：")
    print(str(cache_dir))
    print("=" * 65)
    load_embed_model(allow_download=True)
    print("[OK] 向量模型已就绪。之后扫描建库与混合检索均可在离线状态下进行。")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as e:
        print("[警告] 模型预下载未完成：", e)
        print("仍可继续使用纯本地关键词直搜；在有网络时可重试本脚本。")
        raise SystemExit(2)
