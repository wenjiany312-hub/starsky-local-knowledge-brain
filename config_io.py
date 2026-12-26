"""读写 config.ini，支持知识目录与分区配置原子更新，保留原有注释与排版。"""
from __future__ import annotations

import configparser
import os
import re
import tempfile
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

from app_paths import ensure_config_exists, get_config_file

SOURCE_KEY_RE = re.compile(r"^(\s*)(source_(\d+))(\s*=\s*)(.*?)(\s*)$", re.IGNORECASE)
KV_LINE_RE = re.compile(r"^(\s*)([A-Za-z0-9_.-]+)(\s*=\s*)(.*?)(\s*)$")


def _read_lines(path: str | Path) -> Tuple[List[str], str]:
    with open(path, "r", encoding="utf-8-sig") as f:
        raw = f.read()
    newline = "\r\n" if "\r\n" in raw else "\n"
    lines = raw.splitlines()
    return lines, newline


def _atomic_write_lines(path: str | Path, lines: List[str], newline: str) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".cfg_", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(newline.join(lines))
            if lines:
                f.write(newline)
        os.replace(tmp_path, target)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def load_config(path: Optional[str | Path] = None) -> configparser.ConfigParser:
    cfg_path = Path(path) if path is not None else ensure_config_exists()
    cfg = configparser.ConfigParser(interpolation=None)
    if cfg_path.exists():
        cfg.read(cfg_path, encoding="utf-8-sig")
    return cfg


def _iter_source_rows(lines: List[str]):
    in_section = False
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_section = stripped.lower() == "[knowledge_sources]"
            continue
        if not in_section:
            continue
        m = SOURCE_KEY_RE.match(line)
        if m:
            yield i, m


def list_sources(path: Optional[str | Path] = None) -> List[str]:
    cfg_path = Path(path) if path is not None else get_config_file()
    if not cfg_path.exists():
        return []
    lines, _ = _read_lines(cfg_path)
    values = []
    for _, m in _iter_source_rows(lines):
        val = (m.group(5) or "").strip()
        if val:
            values.append(val)
    return values


def upsert_source(path: Optional[str | Path], new_path: str) -> str:
    """添加知识目录。返回 exists / added。"""
    cfg_path = Path(path) if path is not None else ensure_config_exists()
    new_path = (new_path or "").strip()
    if not new_path:
        raise ValueError("路径不能为空")
    if not cfg_path.exists():
        ensure_config_exists()

    lines, newline = _read_lines(cfg_path)
    rows = list(_iter_source_rows(lines))
    empty_idx = None
    max_idx = 0
    last_row_i = None

    norm_new = os.path.normcase(os.path.abspath(new_path))
    for i, m in rows:
        last_row_i = i
        idx = int(m.group(3))
        max_idx = max(max_idx, idx)
        val = (m.group(5) or "").strip()
        if val and os.path.normcase(os.path.abspath(val)) == norm_new:
            return "exists"
        if not val and empty_idx is None:
            empty_idx = i

    if empty_idx is not None:
        m = SOURCE_KEY_RE.match(lines[empty_idx])
        lines[empty_idx] = f"{m.group(1)}{m.group(2)}{m.group(4)}{new_path}"
        _atomic_write_lines(cfg_path, lines, newline)
        return "added"

    insert_at = last_row_i + 1 if last_row_i is not None else None
    if insert_at is None:
        section_at = None
        for i, line in enumerate(lines):
            if line.strip().lower() == "[knowledge_sources]":
                section_at = i
                break
        if section_at is None:
            if lines and lines[-1].strip():
                lines.append("")
            lines.append("[KNOWLEDGE_SOURCES]")
            section_at = len(lines) - 1
        insert_at = section_at + 1

    lines.insert(insert_at, f"source_{max_idx + 1} = {new_path}")
    _atomic_write_lines(cfg_path, lines, newline)
    return "added"


def remove_source(path: Optional[str | Path], target_path: str) -> bool:
    cfg_path = Path(path) if path is not None else get_config_file()
    target_path = (target_path or "").strip()
    if not target_path or not cfg_path.exists():
        return False
    lines, newline = _read_lines(cfg_path)
    changed = False
    norm_target = os.path.normcase(os.path.abspath(target_path))
    for i, m in _iter_source_rows(lines):
        val = (m.group(5) or "").strip()
        if val and (val.lower() == target_path.lower() or os.path.normcase(os.path.abspath(val)) == norm_target):
            lines[i] = f"{m.group(1)}{m.group(2)}{m.group(4)}"
            changed = True
    if changed:
        _atomic_write_lines(cfg_path, lines, newline)
    return changed


def update_section(path: Optional[str | Path], section_name: str, updates: Dict[str, str]) -> None:
    """在指定 section 内原子更新或追加键值，保留注释与其他分区。"""
    cfg_path = Path(path) if path is not None else ensure_config_exists()
    if not cfg_path.exists():
        ensure_config_exists()

    lines, newline = _read_lines(cfg_path)
    sec_header = f"[{section_name}]"
    sec_lower = sec_header.lower()

    sec_start = None
    sec_end = len(lines)
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if stripped.lower() == sec_lower:
                sec_start = i
            elif sec_start is not None:
                sec_end = i
                break

    # Clean values (prevent newline injection in INI)
    clean_updates: Dict[str, str] = {}
    for k, v in updates.items():
        val_str = "" if v is None else str(v)
        val_str = val_str.replace("\r", " ").replace("\n", " ").strip()
        clean_updates[k.strip()] = val_str

    if sec_start is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append(sec_header)
        for k, v in clean_updates.items():
            lines.append(f"{k} = {v}" if v else f"{k} =")
        _atomic_write_lines(cfg_path, lines, newline)
        return

    handled = set()
    last_kv_idx = sec_start
    for i in range(sec_start + 1, sec_end):
        stripped = lines[i].strip()
        if not stripped or stripped.startswith("#") or stripped.startswith(";"):
            continue
        m = KV_LINE_RE.match(lines[i])
        if m:
            last_kv_idx = i
            key = m.group(2)
            for uk, uv in clean_updates.items():
                if uk.lower() == key.lower():
                    lines[i] = f"{m.group(1)}{key} = {uv}" if uv else f"{m.group(1)}{key} ="
                    handled.add(uk)
                    break

    missing_lines = []
    for uk, uv in clean_updates.items():
        if uk not in handled:
            missing_lines.append(f"{uk} = {uv}" if uv else f"{uk} =")

    if missing_lines:
        insert_pos = last_kv_idx + 1
        for offset, ml in enumerate(missing_lines):
            lines.insert(insert_pos + offset, ml)

    _atomic_write_lines(cfg_path, lines, newline)


def parse_rule_list(raw: Optional[str | Iterable[str]]) -> List[str]:
    """将逗号/分号/换行分隔的字符串或列表规范化为去重后的规则列表。"""
    if raw is None:
        return []
    tokens: List[str] = []
    if isinstance(raw, str):
        parts = re.split(r"[,，;；\r\n]+", raw)
        tokens.extend(parts)
    else:
        for item in raw:
            if item is None:
                continue
            parts = re.split(r"[,，;；\r\n]+", str(item))
            tokens.extend(parts)

    out: List[str] = []
    seen = set()
    for t in tokens:
        clean = t.strip()
        if not clean:
            continue
        key = clean.lower()
        if key not in seen:
            seen.add(key)
            out.append(clean)
    return out


def get_exclude_rules(path: Optional[str | Path] = None) -> Dict[str, List[str]]:
    """读取 [EXCLUDE_RULES]（兼容回退 [SYSTEM]）中的自定义排除目录与敏感关键词。"""
    cfg = load_config(path)
    raw_dirs = ""
    raw_keywords = ""
    if cfg.has_section("EXCLUDE_RULES"):
        raw_dirs = cfg.get("EXCLUDE_RULES", "exclude_dirs", fallback="")
        raw_keywords = cfg.get("EXCLUDE_RULES", "exclude_keywords", fallback="")
    if not raw_dirs and cfg.has_section("SYSTEM"):
        raw_dirs = cfg.get("SYSTEM", "exclude_dirs", fallback="")
    if not raw_keywords and cfg.has_section("SYSTEM"):
        raw_keywords = cfg.get("SYSTEM", "exclude_keywords", fallback="")
    return {
        "exclude_dirs": parse_rule_list(raw_dirs),
        "exclude_keywords": parse_rule_list(raw_keywords),
    }


def save_exclude_rules(
    path: Optional[str | Path],
    exclude_dirs: Optional[str | Iterable[str]] = None,
    exclude_keywords: Optional[str | Iterable[str]] = None,
) -> Dict[str, List[str]]:
    """原子保存自定义排除目录与敏感关键词至 [EXCLUDE_RULES]。"""
    dirs_list = parse_rule_list(exclude_dirs)
    kw_list = parse_rule_list(exclude_keywords)
    update_section(
        path,
        "EXCLUDE_RULES",
        {
            "exclude_dirs": ", ".join(dirs_list),
            "exclude_keywords": ", ".join(kw_list),
        },
    )
    return {
        "exclude_dirs": dirs_list,
        "exclude_keywords": kw_list,
    }


def normalize_extension_list(raw: Optional[str | Iterable[str]]) -> List[str]:
    """将扩展名配置规范化为去重排序的小写带点列表，仅保留受支持白名单后缀。"""
    from security_utils import ALLOWED_EXTENSIONS

    tokens = parse_rule_list(raw)
    out: List[str] = []
    seen = set()
    for t in tokens:
        clean = t.strip().lower()
        if not clean:
            continue
        if not clean.startswith("."):
            clean = "." + clean
        if clean in ALLOWED_EXTENSIONS and clean not in seen:
            seen.add(clean)
            out.append(clean)
    return sorted(out)


def get_enabled_extensions(path: Optional[str | Path] = None) -> List[str]:
    """读取 [SYSTEM] enabled_extensions；未配置时默认仅返回知识文档格式（不含 JSON/YAML/JSONL）。"""
    from security_utils import DEFAULT_KNOWLEDGE_EXTENSIONS

    cfg = load_config(path)
    raw = ""
    if cfg.has_section("SYSTEM"):
        raw = cfg.get("SYSTEM", "enabled_extensions", fallback="").strip()
    if not raw:
        return sorted(DEFAULT_KNOWLEDGE_EXTENSIONS)
    parsed = normalize_extension_list(raw)
    return parsed if parsed else sorted(DEFAULT_KNOWLEDGE_EXTENSIONS)


def is_dev_formats_enabled(path: Optional[str | Path] = None) -> bool:
    """判断当前是否启用了任意开发者/结构化数据格式（.json / .yaml / .jsonl）。"""
    from security_utils import OPTIONAL_DEV_EXTENSIONS

    enabled = set(get_enabled_extensions(path))
    return bool(enabled & OPTIONAL_DEV_EXTENSIONS)


def save_enabled_extensions(
    path: Optional[str | Path],
    extensions: Optional[str | Iterable[str]] = None,
    include_dev: Optional[bool] = None,
) -> List[str]:
    """原子保存允许扫描的扩展名列表至 [SYSTEM] enabled_extensions。"""
    from security_utils import DEFAULT_KNOWLEDGE_EXTENSIONS, OPTIONAL_DEV_EXTENSIONS

    if extensions is not None:
        ext_set = set(normalize_extension_list(extensions))
    else:
        ext_set = set(get_enabled_extensions(path))

    if include_dev is True:
        ext_set |= set(OPTIONAL_DEV_EXTENSIONS)
    elif include_dev is False:
        ext_set -= set(OPTIONAL_DEV_EXTENSIONS)

    if not ext_set:
        ext_set = set(DEFAULT_KNOWLEDGE_EXTENSIONS)

    sorted_exts = sorted(ext_set)
    # 与默认知识文档格式完全一致时，仍显式写入以保证配置清晰可观测
    update_section(
        path,
        "SYSTEM",
        {"enabled_extensions": ", ".join(sorted_exts)},
    )
    return sorted_exts
