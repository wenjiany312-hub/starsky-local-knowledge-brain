"""读写 config.ini，只改知识目录行，保留原有注释与排版。"""
import os
import re

SOURCE_KEY_RE = re.compile(r"^(\s*)(source_(\d+))(\s*=\s*)(.*?)(\s*)$", re.IGNORECASE)


def _read_lines(path: str):
    with open(path, "r", encoding="utf-8-sig") as f:
        raw = f.read()
    newline = "\r\n" if "\r\n" in raw else "\n"
    lines = raw.splitlines()
    return lines, newline


def _write_lines(path: str, lines, newline: str):
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(newline.join(lines))
        if lines:
            f.write(newline)


def _iter_source_rows(lines):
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


def list_sources(path: str):
    if not os.path.exists(path):
        return []
    lines, _ = _read_lines(path)
    values = []
    for _, m in _iter_source_rows(lines):
        val = (m.group(5) or "").strip()
        if val:
            values.append(val)
    return values


def upsert_source(path: str, new_path: str) -> str:
    """添加知识目录。返回 exists / added。"""
    new_path = (new_path or "").strip()
    if not new_path:
        raise ValueError("路径不能为空")
    if not os.path.exists(path):
        raise FileNotFoundError(path)

    lines, newline = _read_lines(path)
    rows = list(_iter_source_rows(lines))
    empty_idx = None
    max_idx = 0
    last_row_i = None

    for i, m in rows:
        last_row_i = i
        idx = int(m.group(3))
        max_idx = max(max_idx, idx)
        val = (m.group(5) or "").strip()
        if val.lower() == new_path.lower():
            return "exists"
        if not val and empty_idx is None:
            empty_idx = i

    if empty_idx is not None:
        m = SOURCE_KEY_RE.match(lines[empty_idx])
        lines[empty_idx] = f"{m.group(1)}{m.group(2)}{m.group(4)}{new_path}"
        _write_lines(path, lines, newline)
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
    _write_lines(path, lines, newline)
    return "added"


def remove_source(path: str, target_path: str) -> bool:
    target_path = (target_path or "").strip()
    if not target_path or not os.path.exists(path):
        return False
    lines, newline = _read_lines(path)
    changed = False
    for i, m in _iter_source_rows(lines):
        val = (m.group(5) or "").strip()
        if val.lower() == target_path.lower():
            lines[i] = f"{m.group(1)}{m.group(2)}{m.group(4)}"
            changed = True
    if changed:
        _write_lines(path, lines, newline)
    return changed
