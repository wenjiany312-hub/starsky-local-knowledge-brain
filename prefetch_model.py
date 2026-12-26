"""首次安装时预下载向量模型到本目录 models/，避免第 3 步才突然断网失败。"""
import os
import sys

os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

from vector_engine import MODEL_CACHE_DIR, load_embed_model


def main():
    print("=" * 65)
    print("正在预下载本地向量模型 BAAI/bge-small-zh-v1.5")
    print("大约 90MB，仅第一次需要网络；缓存目录：")
    print(MODEL_CACHE_DIR)
    print("=" * 65)
    load_embed_model()
    print("[OK] 向量模型已就绪。之后扫描建库可以在离线状态下进行。")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as e:
        print("[警告] 模型预下载未完成：", e)
        print("仍可继续。请在有网络时重新运行本安装脚本，或在建库时自动重试。")
        raise SystemExit(2)
