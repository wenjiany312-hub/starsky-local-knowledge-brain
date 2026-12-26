"""星空本地知识大脑 · 安全本地备份与回滚保护恢复引擎 (backup_restore.py)。

安全与原子性设计：
1. 使用标准库 sqlite3 在线备份 API (src_conn.backup) 导出 SQLite 数据库，WAL 并发读状态下零损坏；
2. 默认 include_config=False 绝不包含 config.ini，防止 API Key 随备份包意外泄露；
   仅在用户显式勾选 include_config=True 时才收录并写入明确安全警告；
3. 每个备份包内置 manifest.json，记录版本号、时间戳、条目统计与文件 SHA-256 校验摘要；
4. 恢复前强制执行 Zip-Slip 路径穿越、绝对路径、符号链接、白名单文件校验、体积炸弹拦截与 SQLite 完整性校验；
5. 恢复前自动生成 pre_restore_rollback_<timestamp>.zip 回滚快照保护当前数据，并原子替换恢复目标文件。
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import shutil
import sqlite3
import stat
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import app_paths
import updater

BACKUP_FORMAT_VERSION = 1
MAX_ARCHIVE_ENTRIES = 50
MAX_UNCOMPRESSED_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB safety cap

ALLOWED_ARCHIVE_FILES = {
    "manifest.json",
    "brain_data/index.sqlite",
    "brain_data/workspace.db",
    "brain_data/documents.json",
    "brain_data/vectors.npy",
    "chat_history.json",
    "notes.json",
    "config.ini",
}

SQLITE_ARCHIVE_FILES = {
    "brain_data/index.sqlite",
    "brain_data/workspace.db",
}


class BackupValidationError(ValueError):
    """备份归档安全校验或完整性校验失败。"""


def get_backups_dir(data_dir: Optional[Path] = None, create: bool = True) -> Path:
    base = Path(data_dir).resolve() if data_dir is not None else app_paths.get_data_dir(create=create)
    bdir = base / "backups"
    if create:
        bdir.mkdir(parents=True, exist_ok=True)
    return bdir


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _sqlite_online_backup(src_db: Path, dst_db: Path) -> None:
    """使用 sqlite3 在线备份 API 安全拷贝数据库（兼容 WAL 模式）。"""
    dst_db.parent.mkdir(parents=True, exist_ok=True)
    src_conn = sqlite3.connect(str(src_db), timeout=10.0)
    try:
        dst_conn = sqlite3.connect(str(dst_db))
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
    finally:
        src_conn.close()


def _verify_sqlite_integrity(db_path: Path) -> None:
    """对恢复前的 SQLite 文件做 quick_check 完整性验证。"""
    try:
        conn = sqlite3.connect(str(db_path), timeout=5.0)
        try:
            row = conn.execute("PRAGMA quick_check").fetchone()
            if not row or str(row[0]).strip().lower() != "ok":
                raise BackupValidationError(f"SQLite 完整性校验失败 ({db_path.name}): {row}")
        finally:
            conn.close()
    except BackupValidationError:
        raise
    except Exception as e:
        raise BackupValidationError(f"无法读取或校验 SQLite 数据库 ({db_path.name}): {e}") from e


def _collect_data_counts(base_dir: Path) -> Dict[str, int]:
    counts: Dict[str, int] = {
        "indexed_files": 0,
        "indexed_chunks": 0,
        "notes": 0,
        "search_history": 0,
        "model_profiles": 0,
        "chat_turns": 0,
    }
    idx_db = base_dir / "brain_data" / "index.sqlite"
    if idx_db.is_file():
        try:
            conn = sqlite3.connect(str(idx_db), timeout=3.0)
            try:
                r1 = conn.execute("SELECT COUNT(*) FROM files").fetchone()
                r2 = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()
                counts["indexed_files"] = int(r1[0]) if r1 else 0
                counts["indexed_chunks"] = int(r2[0]) if r2 else 0
            finally:
                conn.close()
        except Exception:
            pass

    ws_db = base_dir / "brain_data" / "workspace.db"
    if ws_db.is_file():
        try:
            conn = sqlite3.connect(str(ws_db), timeout=3.0)
            try:
                for tbl, key in (
                    ("sticky_notes", "notes"),
                    ("search_history", "search_history"),
                    ("model_profiles", "model_profiles"),
                ):
                    try:
                        r = conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()
                        counts[key] = int(r[0]) if r else 0
                    except Exception:
                        pass
            finally:
                conn.close()
        except Exception:
            pass

    chat_f = base_dir / "chat_history.json"
    if chat_f.is_file():
        try:
            arr = json.loads(chat_f.read_text(encoding="utf-8"))
            if isinstance(arr, list):
                counts["chat_turns"] = len(arr)
            elif isinstance(arr, dict) and arr.get("schema") == 1:
                counts["chat_turns"] = sum(len(s["turns"]) for s in arr["sessions"].values())
        except Exception:
            pass

    return counts


def _unique_backup_path(backups_dir: Path, prefix: str) -> Path:
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    cand = backups_dir / f"{prefix}_{ts}.zip"
    if not cand.exists():
        return cand
    for seq in range(2, 1000):
        cand_seq = backups_dir / f"{prefix}_{ts}_{seq}.zip"
        if not cand_seq.exists():
            return cand_seq
    return backups_dir / f"{prefix}_{ts}_{int(time.time() * 1000)}.zip"


def create_backup(
    data_dir: Optional[Path] = None,
    include_config: bool = False,
    note: str = "",
    is_rollback: bool = False,
    output_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """创建原子化的本地安全备份 ZIP（默认排除 config.ini 防止 API Key 泄露）。"""
    base_dir = Path(data_dir).resolve() if data_dir is not None else app_paths.get_data_dir(create=True)
    backups_dir = Path(output_dir).resolve() if output_dir is not None else get_backups_dir(base_dir, create=True)
    backups_dir.mkdir(parents=True, exist_ok=True)

    prefix = "pre_restore_rollback" if is_rollback else "starsky_backup"
    dest_zip = _unique_backup_path(backups_dir, prefix)

    staging_root = Path(tempfile.mkdtemp(prefix=".backup_stage_", dir=str(backups_dir)))
    tmp_zip = backups_dir / f".{dest_zip.name}.tmp"

    try:
        staged_files: List[Tuple[str, Path]] = []

        # 1. SQLite 在线备份（非包含配置模式下同步脱敏 staged workspace.db 中的 model_profiles.api_key，杜绝任何密钥外泄）
        for rel in ("brain_data/index.sqlite", "brain_data/workspace.db"):
            src = base_dir / rel
            if src.is_file():
                dst = staging_root / rel
                _sqlite_online_backup(src, dst)
                if rel == "brain_data/workspace.db" and not include_config and not is_rollback:
                    try:
                        sc_conn = sqlite3.connect(str(dst), timeout=5.0)
                        try:
                            sc_conn.execute("UPDATE model_profiles SET api_key = ''")
                            sc_conn.commit()
                            sc_conn.execute("VACUUM")
                        finally:
                            sc_conn.close()
                    except Exception:
                        pass
                staged_files.append((rel, dst))

        # 2. 其他非密钥数据文件
        for rel in (
            "brain_data/documents.json",
            "brain_data/vectors.npy",
            "chat_history.json",
            "notes.json",
        ):
            src = base_dir / rel
            if src.is_file():
                dst = staging_root / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                staged_files.append((rel, dst))

        # 3. 仅显式要求时包含 config.ini（默认绝不包含以防 API Key 泄露）
        actual_includes_config = False
        if include_config:
            cfg_src = base_dir / "config.ini"
            if cfg_src.is_file():
                cfg_dst = staging_root / "config.ini"
                shutil.copy2(cfg_src, cfg_dst)
                staged_files.append(("config.ini", cfg_dst))
                actual_includes_config = True

        # 4. 构造 manifest.json
        counts = _collect_data_counts(staging_root)
        file_entries = []
        for rel, fpath in staged_files:
            file_entries.append(
                {
                    "path": rel,
                    "size": fpath.stat().st_size,
                    "sha256": _sha256_file(fpath),
                }
            )

        now_iso = datetime.datetime.now().isoformat(timespec="seconds")
        warning = (
            "警告：此备份包含 config.ini（可能含 API Key），仅限本机迁移使用，切勿公开分享！"
            if actual_includes_config
            else ""
        )
        manifest: Dict[str, Any] = {
            "format_version": BACKUP_FORMAT_VERSION,
            "app_version": updater.APP_VERSION,
            "created_at": now_iso,
            "created_at_epoch": round(time.time(), 3),
            "is_rollback": bool(is_rollback),
            "includes_config": actual_includes_config,
            "note": str(note or "").strip()[:200],
            "security_warning": warning,
            "counts": counts,
            "files": file_entries,
        }

        # 5. 原子打包为 ZIP
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))
            for rel, fpath in staged_files:
                zf.write(fpath, arcname=rel)

        os.replace(tmp_zip, dest_zip)
        zip_size = dest_zip.stat().st_size

        return {
            "ok": True,
            "filename": dest_zip.name,
            "path": str(dest_zip),
            "size": zip_size,
            "size_mb": round(zip_size / (1024 * 1024), 3),
            "includes_config": actual_includes_config,
            "is_rollback": bool(is_rollback),
            "warning": warning,
            "manifest": manifest,
        }
    except Exception:
        if tmp_zip.exists():
            try:
                tmp_zip.unlink()
            except OSError:
                pass
        raise
    finally:
        shutil.rmtree(staging_root, ignore_errors=True)


def _validate_archive_member_name(name: str) -> str:
    """严格防御 Zip-Slip：拦截绝对路径、盘符、.. 穿越、反斜杠与非白名单路径。"""
    if not name or "\x00" in name:
        raise BackupValidationError(f"非法归档条目名称：{name!r}")
    if "\\" in name:
        raise BackupValidationError(f"安全拦截：归档路径包含非法反斜杠 ({name})")
    if name.startswith("/") or name.startswith("~"):
        raise BackupValidationError(f"安全拦截：归档路径包含绝对路径 ({name})")
    if len(name) >= 2 and name[1] == ":":
        raise BackupValidationError(f"安全拦截：归档路径包含盘符 ({name})")

    parts = name.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise BackupValidationError(f"安全拦截：检测到路径穿越 ({name})")

    norm = "/".join(parts)
    if norm not in ALLOWED_ARCHIVE_FILES:
        raise BackupValidationError(f"安全拦截：备份包包含未授权文件 ({norm})")
    return norm


def validate_backup_zip(zip_path: Path) -> Dict[str, Any]:
    """校验备份 ZIP 的路径安全、符号链接拦截、体积上限与 manifest.json 合法性。"""
    zp = Path(zip_path)
    if not zp.is_file():
        raise BackupValidationError(f"备份文件不存在：{zp.name}")

    try:
        zf = zipfile.ZipFile(zp, "r")
    except zipfile.BadZipFile as e:
        raise BackupValidationError(f"无效的 ZIP 备份文件：{e}") from e

    with zf:
        infos = zf.infolist()
        if not infos:
            raise BackupValidationError("备份文件为空")
        if len(infos) > MAX_ARCHIVE_ENTRIES:
            raise BackupValidationError(f"备份条目数量超出安全上限 ({len(infos)} > {MAX_ARCHIVE_ENTRIES})")

        total_uncompressed = 0
        member_names: List[str] = []
        for info in infos:
            if info.is_dir():
                raise BackupValidationError(f"安全拦截：备份包不应包含裸目录条目 ({info.filename})")
            # 拦截符号链接 (Unix external_attr)
            unix_mode = (info.external_attr >> 16) & 0o170000
            if unix_mode == stat.S_IFLNK:
                raise BackupValidationError(f"安全拦截：备份包包含非法符号链接 ({info.filename})")

            # ZipInfo.filename normalizes backslashes on Windows and truncates NULs.
            norm_name = _validate_archive_member_name(info.orig_filename)
            if norm_name != info.filename or norm_name in member_names:
                raise BackupValidationError("备份条目名称不一致或重复")
            total_uncompressed += max(0, int(info.file_size))
            if total_uncompressed > MAX_UNCOMPRESSED_BYTES:
                raise BackupValidationError("安全拦截：备份解压体积超出 2 GiB 安全上限")
            member_names.append(norm_name)

        if "manifest.json" not in member_names:
            raise BackupValidationError("备份文件缺少 manifest.json 元数据清单")

        try:
            manifest_raw = zf.read("manifest.json").decode("utf-8")
            manifest = json.loads(manifest_raw)
        except Exception as e:
            raise BackupValidationError(f"manifest.json 解析失败：{e}") from e

        if not isinstance(manifest, dict) or "format_version" not in manifest:
            raise BackupValidationError("manifest.json 缺少有效的 format_version 字段")

        return {
            "ok": True,
            "manifest": manifest,
            "members": member_names,
            "total_uncompressed_bytes": total_uncompressed,
        }


def list_backups(data_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    """列出本地 backups 目录下的所有备份包（按时间倒序）。"""
    bdir = get_backups_dir(data_dir, create=False)
    if not bdir.is_dir():
        return []

    items: List[Dict[str, Any]] = []
    for p in bdir.iterdir():
        if not p.is_file() or p.suffix.lower() != ".zip" or p.name.startswith("."):
            continue
        st = p.stat()
        entry: Dict[str, Any] = {
            "filename": p.name,
            "path": str(p),
            "size": st.st_size,
            "size_mb": round(st.st_size / (1024 * 1024), 3),
            "mtime": st.st_mtime,
            "created_at": datetime.datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
            "app_version": "",
            "includes_config": False,
            "is_rollback": p.name.startswith("pre_restore_rollback_"),
            "note": "",
            "counts": {},
            "valid": False,
            "error": "",
        }
        try:
            val = validate_backup_zip(p)
            m = val["manifest"]
            entry["valid"] = True
            entry["created_at"] = str(m.get("created_at") or entry["created_at"])
            entry["app_version"] = str(m.get("app_version") or "")
            entry["includes_config"] = bool(m.get("includes_config", "config.ini" in val["members"]))
            entry["is_rollback"] = bool(m.get("is_rollback", entry["is_rollback"]))
            entry["note"] = str(m.get("note") or "")
            entry["counts"] = m.get("counts") if isinstance(m.get("counts"), dict) else {}
        except Exception as e:
            entry["error"] = str(e)
        items.append(entry)

    items.sort(key=lambda x: (x["mtime"], x["filename"]), reverse=True)
    return items


def resolve_safe_backup_file(backup_ref: str | Path, data_dir: Optional[Path] = None, allow_external: bool = False) -> Path:
    """安全解析备份文件路径；默认仅允许 data_dir/backups 下的合法文件名。"""
    raw = str(backup_ref or "").strip()
    if not raw:
        raise BackupValidationError("未指定要恢复的备份文件名")

    bdir = get_backups_dir(data_dir, create=False).resolve()
    if allow_external:
        cand = Path(raw).expanduser().resolve()
        if not cand.is_file():
            raise BackupValidationError(f"备份文件不存在：{cand}")
        return cand

    if "/" in raw or "\\" in raw or ".." in raw or "\x00" in raw:
        raise BackupValidationError("安全拦截：备份文件名不得包含路径分隔符或穿越字符")
    if not raw.lower().endswith(".zip"):
        raise BackupValidationError("备份文件必须为 .zip 格式")

    cand = (bdir / raw).resolve()
    if not cand.is_relative_to(bdir):
        raise BackupValidationError("安全拦截：备份路径越出本地 backups 目录")
    if not cand.is_file():
        raise BackupValidationError(f"未找到指定备份文件：{raw}")
    return cand


def _remove_sqlite_sidecars(db_path: Path) -> None:
    for suffix in ("-wal", "-shm"):
        side = Path(str(db_path) + suffix)
        if side.exists():
            try:
                side.unlink()
            except OSError:
                pass


def restore_backup(
    backup_ref: str | Path,
    data_dir: Optional[Path] = None,
    restore_config: bool = False,
    allow_external: bool = False,
) -> Dict[str, Any]:
    """安全恢复本地备份：校验 ZIP -> 暂存并检验 SQLite -> 自动生成回滚快照 -> 原子替换数据。"""
    base_dir = Path(data_dir).resolve() if data_dir is not None else app_paths.get_data_dir(create=True)
    zip_path = resolve_safe_backup_file(backup_ref, data_dir=base_dir, allow_external=allow_external)

    # 1. 安全与结构校验（拦截 Zip-Slip、符号链接、非法文件、缺 manifest）
    val = validate_backup_zip(zip_path)
    manifest = val["manifest"]
    members = val["members"]

    # 2. 解压至隔离暂存目录，并对所有 SQLite 文件做完整性检查
    staging_root = Path(tempfile.mkdtemp(prefix=".restore_stage_", dir=str(base_dir)))
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            for member in members:
                if member == "manifest.json":
                    continue
                if member == "config.ini" and not restore_config:
                    continue
                target_stage = (staging_root / member).resolve()
                if not target_stage.is_relative_to(staging_root.resolve()):
                    raise BackupValidationError(f"安全拦截：解压目标越出暂存目录 ({member})")
                target_stage.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(member, "r") as src_f, target_stage.open("wb") as dst_f:
                    shutil.copyfileobj(src_f, dst_f, length=1024 * 1024)

        for rel_db in SQLITE_ARCHIVE_FILES:
            staged_db = staging_root / rel_db
            if staged_db.is_file():
                _verify_sqlite_integrity(staged_db)

        # 3. 恢复前自动保存当前数据的回滚快照 (pre_restore_rollback_<timestamp>.zip)
        rollback_info = create_backup(
            data_dir=base_dir,
            include_config=bool(restore_config),
            note=f"恢复 {zip_path.name} 前自动保存的回滚快照",
            is_rollback=True,
        )

        # 4. 原子替换目标文件（SQLite 同时清理残留 -wal / -shm）
        restored_files: List[str] = []
        for member in members:
            if member == "manifest.json":
                continue
            if member == "config.ini" and not restore_config:
                continue
            staged_file = staging_root / member
            if not staged_file.is_file():
                continue
            live_dest = (base_dir / member).resolve()
            if not live_dest.is_relative_to(base_dir):
                raise BackupValidationError(f"安全拦截：目标路径越出数据目录 ({member})")
            live_dest.parent.mkdir(parents=True, exist_ok=True)

            if member in SQLITE_ARCHIVE_FILES:
                _remove_sqlite_sidecars(live_dest)

            tmp_target = live_dest.parent / f".{live_dest.name}.restoring"
            shutil.copy2(staged_file, tmp_target)
            os.replace(tmp_target, live_dest)

            if member in SQLITE_ARCHIVE_FILES:
                _remove_sqlite_sidecars(live_dest)

            restored_files.append(member)

        return {
            "ok": True,
            "restored_from": zip_path.name,
            "restored_files": restored_files,
            "restored_config": "config.ini" in restored_files,
            "rollback_backup": {
                "filename": rollback_info["filename"],
                "path": rollback_info["path"],
                "size": rollback_info["size"],
            },
            "manifest": manifest,
            "message": f"已恢复备份 {zip_path.name}（恢复前已自动保存回滚快照 {rollback_info['filename']}）",
        }
    finally:
        shutil.rmtree(staging_root, ignore_errors=True)
