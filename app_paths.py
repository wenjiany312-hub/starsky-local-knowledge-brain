"""应用代码与用户数据目录解耦管理。

支持通过环境变量 STARSKY_DATA_DIR 指定独立用户数据目录；
未设置时默认兼容当前便携目录（不覆盖已有配置）。
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
CONFIG_EXAMPLE_FILE = APP_DIR / "config.example.ini"


def get_data_dir() -> Path:
    """获取当前生效的用户数据根目录。"""
    env_dir = (os.environ.get("STARSKY_DATA_DIR") or "").strip()
    if env_dir:
        p = Path(env_dir).expanduser().resolve()
        p.mkdir(parents=True, exist_ok=True)
        return p
    return APP_DIR


def get_config_file() -> Path:
    return get_data_dir() / "config.ini"


def get_brain_data_dir() -> Path:
    return get_data_dir() / "brain_data"


def get_vectors_file() -> Path:
    return get_brain_data_dir() / "vectors.npy"


def get_docs_file() -> Path:
    return get_brain_data_dir() / "documents.json"


def get_db_file() -> Path:
    return get_brain_data_dir() / "index.sqlite"


def get_upload_dir() -> Path:
    return get_data_dir() / "knowledge_files"


def get_history_file() -> Path:
    return get_data_dir() / "chat_history.json"


def get_notes_file() -> Path:
    return get_data_dir() / "notes.json"


def get_model_cache_dir() -> Path:
    d = get_data_dir() / "models"
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_log_file() -> Path:
    return get_data_dir() / "launcher_debug.log"


def ensure_config_exists() -> Path:
    """确保用户数据目录中存在 config.ini；已有文件绝不覆盖。"""
    cfg_path = get_config_file()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    if not cfg_path.exists():
        if CONFIG_EXAMPLE_FILE.exists():
            shutil.copyfile(CONFIG_EXAMPLE_FILE, cfg_path)
        else:
            cfg_path.write_text(
                "[KNOWLEDGE_SOURCES]\nsource_1 =\n\n"
                "[AI_MODEL]\nmode = local\nprovider = ollama\n"
                "api_base = http://127.0.0.1:11434/v1\napi_key =\n"
                "model_name = qwen2.5:7b\nstrict_offline = false\n"
                "prompt_preset = general\n\n"
                "[SYSTEM]\nport = 8000\nchunk_size = 600\nchunk_overlap = 100\n"
                "max_chunks_per_file = 500\ntop_k = 8\nenable_vector = true\n"
                "max_upload_mb = 50\n",
                encoding="utf-8",
            )
    return cfg_path
