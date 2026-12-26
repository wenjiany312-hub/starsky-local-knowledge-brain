"""安全边界工具：上传白名单、文件名清洗、越权路径校验与原生文件/目录操作。"""
from __future__ import annotations

import os
import platform
import re
import string
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import config_io
from app_paths import get_upload_dir

DEFAULT_KNOWLEDGE_EXTENSIONS = {
    ".pdf",
    ".docx",
    ".pptx",
    ".xlsx",
    ".xls",
    ".csv",
    ".xmind",
    ".md",
    ".html",
    ".htm",
    ".txt",
}
OPTIONAL_DEV_EXTENSIONS = {
    ".json",
    ".yaml",
    ".jsonl",
}
ALLOWED_EXTENSIONS = DEFAULT_KNOWLEDGE_EXTENSIONS | OPTIONAL_DEV_EXTENSIONS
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


MACOS_EXCLUDED_VOLUME_NAMES = {
    "macintosh hd",
    "macintosh hd - data",
    "preboot",
    "vm",
    "recovery",
    "update",
    "xarts",
    "iscpreboot",
    "hardware",
    "timemachine",
    "time machine",
    "backups",
}

DEFAULT_CANDIDATE_SAFETY_TIP = (
    "仅检测目录是否存在，绝不预扫描未勾选内容；正式扫描时自动跳过系统目录、隐藏缓存目录、符号链接与隐私敏感词文件。"
)


def _is_macos_system_or_tm_volume(vol_name: str, vol_path: Path) -> bool:
    low = (vol_name or "").strip().lower()
    if not low or low.startswith("."):
        return True
    if low in MACOS_EXCLUDED_VOLUME_NAMES:
        return True
    if "time machine" in low or "timemachine" in low or low.startswith("com.apple."):
        return True
    try:
        if os.path.islink(vol_path) and os.path.realpath(vol_path) == "/":
            return True
    except OSError:
        return True
    return False


def discover_roots(
    platform_name: Optional[str] = None,
    home_dir: Optional[Path | str] = None,
    volumes_dir: Optional[Path | str] = None,
    custom_candidates: Optional[List[Any]] = None,
    windows_drives: Optional[Iterable[str]] = None,
    configured_sources: Optional[Iterable[str]] = None,
) -> Dict[str, Any]:
    """安全发现常见用户资料区与非系统数据盘/外置卷候选路径。

    绝对安全红线：
    - 仅执行 os.path.exists / os.path.isdir（以及 /Volumes 顶层单层目录名列举）；
    - 严禁对任何候选目录执行 os.walk、rglob 或文件数量统计。
    """
    plat = (platform_name if platform_name is not None else sys.platform).lower()
    home = Path(home_dir) if home_dir is not None else Path.home()

    existing_sources = configured_sources if configured_sources is not None else config_io.list_sources()
    norm_configured = {
        os.path.normcase(os.path.abspath(os.path.expanduser(s)))
        for s in existing_sources
        if (s or "").strip()
    }

    candidates: List[Dict[str, Any]] = []
    seen_paths = set()

    def _append_candidate(
        cid: str,
        name: str,
        path_str: str,
        category: str,
        recommended: bool = True,
        safety_tip: str = DEFAULT_CANDIDATE_SAFETY_TIP,
        exists_override: Optional[bool] = None,
    ) -> None:
        raw_p = (path_str or "").strip()
        if not raw_p:
            return
        norm_key = os.path.normcase(raw_p)
        if norm_key in seen_paths:
            return
        seen_paths.add(norm_key)
        exists = bool(exists_override) if exists_override is not None else (os.path.exists(raw_p) and os.path.isdir(raw_p))
        already_cfg = False
        try:
            already_cfg = os.path.normcase(os.path.abspath(raw_p)) in norm_configured
        except Exception:
            already_cfg = norm_key in norm_configured
        candidates.append(
            {
                "id": cid,
                "name": name,
                "path": raw_p,
                "category": category,
                "exists": exists,
                "recommended": recommended,
                "already_configured": already_cfg,
                "safety_tip": safety_tip,
            }
        )

    if custom_candidates is not None:
        for idx, item in enumerate(custom_candidates, 1):
            if isinstance(item, str):
                p_str = item.strip()
                label = os.path.basename(p_str.rstrip("/\\")) or p_str
                _append_candidate(
                    cid=f"custom_{idx}",
                    name=label,
                    path_str=p_str,
                    category="custom",
                    recommended=True,
                )
            elif isinstance(item, dict):
                p_str = str(item.get("path") or "").strip()
                if not p_str:
                    continue
                label = str(item.get("name") or os.path.basename(p_str.rstrip("/\\")) or p_str)
                _append_candidate(
                    cid=str(item.get("id") or f"custom_{idx}"),
                    name=label,
                    path_str=p_str,
                    category=str(item.get("category") or "custom"),
                    recommended=bool(item.get("recommended", True)),
                    safety_tip=str(item.get("safety_tip") or DEFAULT_CANDIDATE_SAFETY_TIP),
                    exists_override=item.get("exists") if "exists" in item else None,
                )
        sys_warning = (
            "不建议直接扫描系统根目录（如 C:\\ 或 /）；请仅勾选包含个人工作文档的目录或数据盘。"
        )
    elif plat == "darwin":
        common_items = [
            ("desktop", "桌面 (Desktop)", home / "Desktop"),
            ("documents", "文稿 (Documents)", home / "Documents"),
            ("downloads", "下载 (Downloads)", home / "Downloads"),
        ]
        for cid, label, p in common_items:
            _append_candidate(cid, label, str(p), "user_common", recommended=True)

        vol_root = Path(volumes_dir) if volumes_dir is not None else Path("/Volumes")
        if vol_root.exists() and vol_root.is_dir():
            try:
                entries = sorted(os.listdir(vol_root))
            except OSError:
                entries = []
            for vname in entries:
                vpath = vol_root / vname
                if _is_macos_system_or_tm_volume(vname, vpath):
                    continue
                if os.path.exists(vpath) and os.path.isdir(vpath):
                    _append_candidate(
                        cid=f"volume_{vname}",
                        name=f"外置卷 · {vname}",
                        path_str=str(vpath),
                        category="external_volume",
                        recommended=False,
                        safety_tip=(
                            "外置数据盘仅列出卷根路径（绝不预遍历）；勾选扫描时将自动跳过系统目录、隐藏缓存目录与敏感词文件。"
                        ),
                        exists_override=True,
                    )
        sys_warning = "已自动屏蔽系统主盘与 Time Machine 备份卷；不建议直接扫描 / 根目录或 ~/Library 系统目录。"
    elif plat.startswith("win"):
        common_items = [
            ("desktop", "桌面 (Desktop)", os.path.join(str(home), "Desktop")),
            ("documents", "文档 (Documents)", os.path.join(str(home), "Documents")),
            ("downloads", "下载 (Downloads)", os.path.join(str(home), "Downloads")),
        ]
        for cid, label, p_str in common_items:
            _append_candidate(cid, label, p_str, "user_common", recommended=True)

        if windows_drives is not None:
            for d in windows_drives:
                d_str = str(d).strip()
                if not d_str:
                    continue
                if len(d_str) == 1 and d_str.isalpha():
                    d_str = f"{d_str.upper()}:\\"
                if d_str.upper().startswith("C:"):
                    continue
                _append_candidate(
                    cid=f"drive_{d_str[0].lower()}",
                    name=f"数据盘 ({d_str})",
                    path_str=d_str,
                    category="data_drive",
                    recommended=False,
                    safety_tip=(
                        "非系统数据盘；扫描时将自动跳过 $RECYCLE.BIN、System Volume Information、Windows、Program Files、缓存目录及隐私敏感词文件。"
                    ),
                    exists_override=True,
                )
        else:
            for letter in string.ascii_uppercase[3:]:  # D - Z
                drive_root = f"{letter}:\\"
                if os.path.exists(drive_root) and os.path.isdir(drive_root):
                    _append_candidate(
                        cid=f"drive_{letter.lower()}",
                        name=f"数据盘 ({drive_root})",
                        path_str=drive_root,
                        category="data_drive",
                        recommended=False,
                        safety_tip=(
                            "非系统数据盘；扫描时将自动跳过 $RECYCLE.BIN、System Volume Information、Windows、Program Files、缓存目录及隐私敏感词文件。"
                        ),
                        exists_override=True,
                    )
        sys_warning = "不建议直接扫描 C:\\ 系统根目录（系统文件庞大且受权限保护），请优先勾选桌面/文档/下载或 D:\\–Z:\\ 数据盘。"
    else:
        for cid, label, p in [
            ("desktop", "桌面 (Desktop)", home / "Desktop"),
            ("documents", "文档 (Documents)", home / "Documents"),
            ("downloads", "下载 (Downloads)", home / "Downloads"),
        ]:
            _append_candidate(cid, label, str(p), "user_common", recommended=True)
        sys_warning = "不建议直接扫描 / 系统根目录，请优先勾选个人工作文档目录。"

    return {
        "platform": plat,
        "safety_notice": (
            "本向导仅检测候选目录是否存在（绝不对未勾选目录执行递归遍历或文件统计）；"
            "扫描时默认自动跳过系统目录、隐藏与缓存目录、符号链接及敏感词文件。"
        ),
        "system_root_warning": sys_warning,
        "candidates": candidates,
    }
