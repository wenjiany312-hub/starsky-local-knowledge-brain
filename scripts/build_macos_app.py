"""在 macOS 本机现场组装原生 `星空知识大脑.app` Bundle 与可选桌面图标。

特点：
- 保留系统的下载来源和隔离属性。
- 支持 --apps-dir / --desktop-dir / --data-dir 沙盒覆盖，绝不污染真实系统目录。
- 生成后自动调用 `plutil -lint` 校验 Info.plist 合法性。
"""
from __future__ import annotations

import argparse
import os
import platform
import plistlib
import shlex
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import Dict, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


from updater import APP_VERSION


def build_macos_app(
    project_dir: Path = REPO_ROOT,
    apps_dir: Optional[Path] = None,
    desktop_dir: Optional[Path] = None,
    create_desktop_icon: bool = True,
    data_dir: Optional[Path] = None,
    app_name: str = "星空知识大脑",
    icon_icns: Optional[Path] = None,
    bundle_id: str = "com.starsky.local-knowledge-brain",
) -> Dict[str, str]:
    project_dir = Path(project_dir).resolve()
    target_apps_dir = Path(apps_dir).expanduser().resolve() if apps_dir else (Path.home() / "Applications")
    target_apps_dir.mkdir(parents=True, exist_ok=True)

    # 准备 .icns 图标
    icns_source = Path(icon_icns).resolve() if icon_icns else (project_dir / "assets" / "brain.icns")
    if not icns_source.exists():
        from scripts.build_icons import build_all_icons

        icon_out_dir = icns_source.parent
        built = build_all_icons(icon_out_dir, sync_root_ico=False)
        if built.get("icns"):
            icns_source = Path(built["icns"])

    bundle_path = target_apps_dir / f"{app_name}.app"
    contents_dir = bundle_path / "Contents"
    macos_dir = contents_dir / "MacOS"
    resources_dir = contents_dir / "Resources"

    # 重建干净 Bundle 结构
    if bundle_path.exists() or bundle_path.is_symlink():
        if bundle_path.is_symlink() or bundle_path.is_file():
            bundle_path.unlink()
        else:
            shutil.rmtree(bundle_path)

    macos_dir.mkdir(parents=True, exist_ok=True)
    resources_dir.mkdir(parents=True, exist_ok=True)

    # 1. Info.plist
    # 使用 LSUIElement=True 搭配 launcher_service.py --detach，确保 .app 在拉起独立后台服务或
    # 复用已有实例后立即退出，绝不在 LaunchServices 中遗留无 Cocoa 事件循环的僵死前台进程。
    plist_data = {
        "CFBundleDevelopmentRegion": "zh_CN",
        "CFBundleDisplayName": app_name,
        "CFBundleExecutable": "launcher",
        "CFBundleIconFile": "brain",
        "CFBundleIdentifier": bundle_id,
        "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleName": app_name,
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": APP_VERSION,
        "CFBundleVersion": APP_VERSION,
        "LSMinimumSystemVersion": "12.0",
        "LSUIElement": True,
        "NSHighResolutionCapable": True,
    }
    plist_path = contents_dir / "Info.plist"
    with open(plist_path, "wb") as f:
        plistlib.dump(plist_data, f, fmt=plistlib.FMT_XML, sort_keys=True)

    # 校验 Info.plist
    plutil_bin = shutil.which("plutil")
    if plutil_bin:
        lint = subprocess.run([plutil_bin, "-lint", str(plist_path)], capture_output=True, text=True)
        if lint.returncode != 0:
            raise RuntimeError(f"Info.plist 校验失败：{lint.stderr or lint.stdout}")

    # 2. 复制图标资源
    dest_icns = resources_dir / "brain.icns"
    if icns_source.exists():
        shutil.copyfile(icns_source, dest_icns)

    # 3. 写入无黑框 launcher 启动脚本
    quoted_project = shlex.quote(str(project_dir))
    data_dir_line = ""
    if data_dir:
        quoted_data = shlex.quote(str(Path(data_dir).expanduser().resolve()))
        data_dir_line = f'export STARSKY_DATA_DIR="${{STARSKY_DATA_DIR:-{quoted_data}}}"\n'

    launcher_script = (
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        'export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin:${PATH:-}"\n'
        f"PROJECT_DIR={quoted_project}\n"
        f"{data_dir_line}"
        'cd "$PROJECT_DIR"\n'
        'PY_BIN="$PROJECT_DIR/.venv/bin/python"\n'
        'if [ ! -x "$PY_BIN" ]; then\n'
        '  PY_BIN="$(command -v python3 || true)"\n'
        "fi\n"
        'if [ -z "$PY_BIN" ]; then\n'
        '  if [ "${STARSKY_NO_GUI:-0}" != "1" ]; then\n'
        '    osascript -e \'display dialog "未找到运行环境 .venv，请先双击 install-macos.command 完成一键安装。" with title "星空本地知识大脑" buttons {"好的"} default button 1 with icon stop\' || true\n'
        "  fi\n"
        "  exit 1\n"
        "fi\n"
        'exec "$PY_BIN" "$PROJECT_DIR/launcher_service.py" --detach "$@"\n'
    )
    launcher_path = macos_dir / "launcher"
    launcher_path.write_text(launcher_script, encoding="utf-8")
    launcher_path.chmod(launcher_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    # 3.5 真实安装目录刷新 LaunchServices 缓存，确保系统立刻识别更新后的 LSUIElement 与版本号
    if apps_dir is None and platform.system() == "Darwin":
        lsregister = Path(
            "/System/Library/Frameworks/CoreServices.framework/Frameworks/"
            "LaunchServices.framework/Support/lsregister"
        )
        if lsregister.is_file():
            subprocess.run([str(lsregister), "-f", str(bundle_path)], capture_output=True)

    # 4. 可选创建桌面图标（软链至 .app Bundle）
    desktop_link_str = ""
    if create_desktop_icon:
        target_desktop = Path(desktop_dir).expanduser().resolve() if desktop_dir else (Path.home() / "Desktop")
        target_desktop.mkdir(parents=True, exist_ok=True)
        desktop_link = target_desktop / f"{app_name}.app"
        if desktop_link.is_symlink() or desktop_link.is_file():
            desktop_link.unlink()
        elif desktop_link.exists():
            shutil.rmtree(desktop_link)
        desktop_link.symlink_to(bundle_path)
        desktop_link_str = str(desktop_link)

    return {
        "app_bundle": str(bundle_path),
        "info_plist": str(plist_path),
        "launcher": str(launcher_path),
        "icon": str(dest_icns) if dest_icns.exists() else "",
        "desktop_link": desktop_link_str,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="组装 macOS 原生 星空知识大脑.app 与桌面图标")
    parser.add_argument("--project-dir", type=str, default=str(REPO_ROOT), help="项目源码根目录")
    parser.add_argument("--apps-dir", type=str, default=None, help="安装 .app 的目录（默认 ~/Applications）")
    parser.add_argument("--desktop-dir", type=str, default=None, help="桌面图标目录（默认 ~/Desktop）")
    parser.add_argument("--no-desktop", action="store_true", help="不在桌面创建快捷图标")
    parser.add_argument("--data-dir", type=str, default=None, help="可选：写入 launcher 的默认 STARSKY_DATA_DIR")
    parser.add_argument("--app-name", type=str, default="星空知识大脑", help="应用名称")
    parser.add_argument("--icon", type=str, default=None, help="自定义 .icns 图标路径")
    args = parser.parse_args(argv)

    res = build_macos_app(
        project_dir=Path(args.project_dir),
        apps_dir=Path(args.apps_dir) if args.apps_dir else None,
        desktop_dir=Path(args.desktop_dir) if args.desktop_dir else None,
        create_desktop_icon=not args.no_desktop,
        data_dir=Path(args.data_dir) if args.data_dir else None,
        app_name=args.app_name,
        icon_icns=Path(args.icon) if args.icon else None,
    )
    print(f"[OK] macOS 应用已组装：{res['app_bundle']}")
    if res["desktop_link"]:
        print(f"[OK] 桌面图标已创建：{res['desktop_link']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
