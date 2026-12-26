"""应用代码与用户数据目录彻底解耦管理。

数据目录解析优先级（从高到低）：
1. 环境变量 STARSKY_DATA_DIR（最高优先级，用于沙盒测试或高级用户自定义）
2. 程序根目录存在便携标记文件 portable.flag（便携 U 盘 / 绿色版模式，数据放程序目录）
3. 系统标准用户数据目录（程序升级不会覆盖用户配置、索引与便签）：
   - macOS:   ~/Library/Application Support/StarskyBrain
   - Windows: %LOCALAPPDATA%\\StarskyBrain
   - Linux:   $XDG_DATA_HOME/StarskyBrain 或 ~/.local/share/StarskyBrain
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import Mapping, Optional, Tuple

APP_DIR = Path(__file__).resolve().parent
CONFIG_EXAMPLE_FILE = APP_DIR / "config.example.ini"
PORTABLE_FLAG_NAME = "portable.flag"
APP_DATA_FOLDER_NAME = "StarskyBrain"


def resolve_data_dir(
    app_dir: Optional[Path] = None,
    env: Optional[Mapping[str, str]] = None,
    platform_name: Optional[str] = None,
    home_dir: Optional[Path] = None,
) -> Tuple[Path, str]:
    """纯函数解析用户数据目录与来源模式，不产生磁盘副作用（便于跨平台单元测试）。

    返回 (data_dir_path, source_mode)，其中 source_mode 为 'env' | 'portable' | 'standard'。
    """
    base_app = Path(app_dir) if app_dir is not None else APP_DIR
    env_map = env if env is not None else os.environ
    plat = (platform_name if platform_name is not None else sys.platform).lower()
    home = Path(home_dir) if home_dir is not None else Path.home()

    env_override = (env_map.get("STARSKY_DATA_DIR") or "").strip()
    if env_override:
        return Path(env_override).expanduser().resolve(), "env"

    if (base_app / PORTABLE_FLAG_NAME).exists():
        return base_app.resolve(), "portable"

    if plat == "darwin":
        return (home / "Library" / "Application Support" / APP_DATA_FOLDER_NAME).resolve(), "standard"

    if plat.startswith("win"):
        local_app = (env_map.get("LOCALAPPDATA") or "").strip()
        if local_app:
            return (Path(local_app) / APP_DATA_FOLDER_NAME), "standard"
        return (home / "AppData" / "Local" / APP_DATA_FOLDER_NAME), "standard"

    xdg_data = (env_map.get("XDG_DATA_HOME") or "").strip()
    if xdg_data:
        return (Path(xdg_data).expanduser() / APP_DATA_FOLDER_NAME).resolve(), "standard"
    return (home / ".local" / "share" / APP_DATA_FOLDER_NAME).resolve(), "standard"


def get_data_dir_mode() -> str:
    _, mode = resolve_data_dir()
    return mode


def get_data_dir(create: bool = True) -> Path:
    """获取当前生效的用户数据根目录。"""
    p, _ = resolve_data_dir()
    if create:
        p.mkdir(parents=True, exist_ok=True)
    return p


def get_config_file() -> Path:
    return get_data_dir() / "config.ini"


def get_runtime_file() -> Path:
    return get_data_dir() / "runtime.json"


def get_brain_data_dir() -> Path:
    return get_data_dir() / "brain_data"


def get_vectors_file() -> Path:
    return get_brain_data_dir() / "vectors.npy"


def get_docs_file() -> Path:
    return get_brain_data_dir() / "documents.json"


def get_db_file() -> Path:
    return get_brain_data_dir() / "index.sqlite"


def get_workspace_db_file() -> Path:
    return get_brain_data_dir() / "workspace.db"


def get_upload_dir() -> Path:
    return get_data_dir() / "knowledge_files"


def get_history_file() -> Path:
    return get_data_dir() / "chat_history.json"


def get_notes_file() -> Path:
    return get_data_dir() / "notes.json"


def get_model_cache_dir(create: bool = True) -> Path:
    d = get_data_dir(create=create) / "models"
    if create:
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
