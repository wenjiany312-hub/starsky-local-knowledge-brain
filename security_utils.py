"""安全边界工具：上传白名单、文件名清洗、越权路径校验与原生文件/目录操作。"""
from __future__ import annotations

import os
import platform
import re
import subprocess
from pathlib import Path
from typing import Iterable, List, Optional, Tuple

import config_io
from app_paths import get_upload_dir

ALLOWED_EXTENSIONS = {
    ".pdf",
    ".docx",
    ".pptx",
    ".xlsx",
    ".xls",
    ".xmind",
    ".html",
    ".htm",
    ".json",
    ".txt",
    ".md",
    ".jsonl",
    ".yaml",
    ".csv",
}
UNSAFE_FILENAME_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def sanitize_filename(raw_filename: str) -> Tuple[bool, str, str]:
    """清洗上传文件名并校验后缀白名单。返回 (ok, safe_name, error_message)。"""
    name = (raw_filename or "").strip()
    if not name:
        return False, "", "文件名为空"

    # 取最后一段，防止携带 ../ 或 Windows 反斜杠路径穿越
    name = name.replace("\\", "/").split("/")[-1].strip()
    name = UNSAFE_FILENAME_CHARS_RE.sub("_", name)
    name = name.lstrip(".").strip()
    if not name:
        return False, "", "非法文件名"

    stem, ext = os.path.splitext(name)
    ext_lower = ext.lower()
    if ext_lower not in ALLOWED_EXTENSIONS:
        allowed_str = " / ".join(sorted(ALLOWED_EXTENSIONS))
        return False, "", f"不支持的文件类型 ({ext_lower or '无后缀'})，仅允许：{allowed_str}"

    stem = stem.strip(" ._") or "document"
    if len(stem) > 120:
        stem = stem[:120]

    return True, f"{stem}{ext_lower}", ""


def resolve_unique_upload_path(upload_dir: Path, safe_name: str) -> Path:
    """若同名文件已存在则自动重命名（doc.pdf -> doc_2.pdf），防止静默覆盖。"""
    upload_dir.mkdir(parents=True, exist_ok=True)
    candidate = upload_dir / safe_name
    if not candidate.exists():
        return candidate

    stem, ext = os.path.splitext(safe_name)
    counter = 2
    while True:
        alt = upload_dir / f"{stem}_{counter}{ext}"
        if not alt.exists():
            return alt
        counter += 1


def get_allowed_roots(cfg=None) -> List[Path]:
    """获取所有白名单根目录（已配置的知识目录 + 上传目录）。"""
    roots: List[Path] = []
    seen = set()

    def _add(p_str: str | Path):
        try:
            rp = Path(p_str).expanduser().resolve()
            key = os.path.normcase(str(rp))
            if key not in seen:
                seen.add(key)
                roots.append(rp)
        except Exception:
            pass

    _add(get_upload_dir())
    if cfg is None:
        cfg = config_io.load_config()
    if cfg.has_section("KNOWLEDGE_SOURCES"):
        for _, v in cfg.items("KNOWLEDGE_SOURCES"):
            v = (v or "").strip()
            if v:
                _add(v)
    return roots


def is_path_allowed(
    target_path: str,
    allowed_roots: Optional[Iterable[Path | str]] = None,
    must_exist: bool = True,
) -> Tuple[bool, Optional[Path], str]:
    """严格校验目标路径是否位于已配置白名单目录内（防 ../ 与软链越权）。"""
    raw = (target_path or "").strip()
    if not raw or "\x00" in raw:
        return False, None, "路径无效"

    try:
        resolved = Path(raw).expanduser().resolve()
    except Exception:
        return False, None, "路径解析失败"

    roots = [Path(r).expanduser().resolve() for r in allowed_roots] if allowed_roots is not None else get_allowed_roots()
    in_root = False
    for root in roots:
        try:
            if resolved == root or resolved.is_relative_to(root):
                in_root = True
                break
        except ValueError:
            continue

    if not in_root:
        return False, None, "安全拦截：仅允许操作已配置知识库目录或上传目录内的文件"

    if must_exist and not resolved.exists():
        return False, None, f"目标文件不存在：{resolved.name}"

    return True, resolved, ""


def open_file_location(resolved_path: Path) -> Tuple[bool, str]:
    """在系统文件管理器中定位并高亮文件。"""
    sys_name = platform.system()
    try:
        if sys_name == "Darwin":
            subprocess.Popen(["open", "-R", str(resolved_path)])
            return True, f"已在 Finder 中定位：{resolved_path.name}"
        if sys_name == "Windows":
            subprocess.Popen(["explorer", f"/select,{str(resolved_path)}"])
            return True, f"已在资源管理器中定位：{resolved_path.name}"
        parent = resolved_path.parent if resolved_path.is_file() else resolved_path
        subprocess.Popen(["xdg-open", str(parent)])
        return True, f"已打开所在目录：{parent.name}"
    except Exception as e:
        return False, f"打开所在位置失败：{e}"


def open_file_native(resolved_path: Path) -> Tuple[bool, str]:
    """使用系统默认应用打开原文件。"""
    if not resolved_path.is_file():
        return False, "只能打开文件，不能直接打开目录"
    sys_name = platform.system()
    try:
        if sys_name == "Darwin":
            subprocess.Popen(["open", str(resolved_path)])
            return True, f"已调用系统应用打开：{resolved_path.name}"
        if sys_name == "Windows":
            os.startfile(str(resolved_path))  # type: ignore[attr-defined]
            return True, f"已调用系统应用打开：{resolved_path.name}"
        subprocess.Popen(["xdg-open", str(resolved_path)])
        return True, f"已调用系统应用打开：{resolved_path.name}"
    except Exception as e:
        return False, f"打开原文件失败：{e}"


def pick_folder_native() -> Tuple[bool, str, str]:
    """调起系统原生文件夹选择器。返回 (ok, selected_path, message)。"""
    sys_name = platform.system()
    try:
        if sys_name == "Darwin":
            script = 'POSIX path of (choose folder with prompt "请选择要接入知识大脑的文件夹")'
            res = subprocess.run(
                ["osascript", "-e", script],
                capture_output=True,
                text=True,
                timeout=120,
            )
            if res.returncode != 0:
                if "-128" in (res.stderr or ""):
                    return False, "", "已取消选择文件夹"
                return False, "", f"调起目录选择器失败：{res.stderr.strip() or '未知错误'}"
            chosen = res.stdout.strip().rstrip("/") or "/"
            return True, chosen, "已选择文件夹"

        if sys_name == "Windows":
            ps_code = (
                "Add-Type -AssemblyName System.Windows.Forms; "
                "$d = New-Object System.Windows.Forms.FolderBrowserDialog; "
                "$d.Description = '请选择要接入知识大脑的文件夹'; "
                "if ($d.ShowDialog() -eq 'OK') { Write-Output $d.SelectedPath }"
            )
            res = subprocess.run(
                ["powershell", "-NoProfile", "-STA", "-Command", ps_code],
                capture_output=True,
                text=True,
                timeout=120,
            )
            chosen = res.stdout.strip()
            if not chosen:
                return False, "", "已取消选择文件夹"
            return True, chosen, "已选择文件夹"

        return False, "", "当前系统暂不支持原生目录弹窗，请直接粘贴文件夹路径"
    except subprocess.TimeoutExpired:
        return False, "", "选择文件夹超时，请重试"
    except Exception as e:
        return False, "", f"选择文件夹失败：{e}"
