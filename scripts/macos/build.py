"""Build from an explicit runtime allowlist, optionally sign with Developer ID."""
import argparse
import hashlib
import plistlib
import shutil
import subprocess
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
FILES = """LICENSE THIRD_PARTY_LICENSES.md pyproject.toml uv.lock config.example.ini
app_paths.py backup_restore.py config_io.py doctor.py exporter.py indexer.py
launcher_service.py mcp_server.py model_adapter.py notes_store.py prefetch_model.py
security_utils.py updater.py vector_engine.py web_app.py index.html marked.min.js
sanitizer.js brain.ico assets/brain.ico assets/brain_icon_1024.png""".split()


def run(*args):
    subprocess.run(args, check=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path, help="New output directory outside the checkout")
    parser.add_argument("--identity", help="Developer ID Application certificate name")
    args = parser.parse_args()
    out = args.output.resolve()
    if out.is_relative_to(ROOT):
        parser.error("Use an output directory outside the checkout")
    if args.identity and not args.identity.startswith("Developer ID Application: "):
        parser.error("Developer ID Application required")
    out.mkdir(parents=True)
    stage = out / "image"
    app = stage / "星空知识大脑.app"
    contents = app / "Contents"
    binary = contents / "MacOS/StarskyBrain"
    resources = contents / "Resources"
    binary.parent.mkdir(parents=True)
    resources.mkdir()
    program = resources / "program"
    for name in FILES:
        src = ROOT / name
        if not src.is_file() or src.is_symlink() or not src.resolve().is_relative_to(ROOT):
            raise ValueError(name)
        dst = program / name
        dst.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(src, dst)
    version = tomllib.loads((program / "pyproject.toml").read_text())["project"]["version"]
    lock = hashlib.sha256((program / "uv.lock").read_bytes()).hexdigest()[:16]
    shutil.copyfile(HERE / "bootstrap.sh", resources / "bootstrap.sh")
    shutil.copyfile(ROOT / "assets/brain.icns", resources / "brain.icns")
    info = dict(CFBundleName="星空知识大脑", CFBundleExecutable=binary.name,
                CFBundleIdentifier="com.starsky.local-knowledge-brain", CFBundleIconFile="brain.icns",
                CFBundlePackageType="APPL", CFBundleVersion=version, CFBundleShortVersionString=version,
                LSMinimumSystemVersion="14.0", StarskyRuntime=version + "-" + lock)
    (contents / "Info.plist").write_bytes(plistlib.dumps(info))
    run("xcrun", "swiftc", "-target", "arm64-apple-macosx14.0", "-O", "-module-cache-path",
        out / "modules", HERE / "main.swift", "-o", binary)
    run("plutil", "-lint", contents / "Info.plist")
    (stage / "Applications").symlink_to("/Applications")
    (stage / "安装说明.txt").write_text(
        "先在旧版中停止本地服务。把应用拖到 Applications 后双击，首次启动需联网下载运行环境。\n"
        "已有同名应用请先移到备份目录，保留旧程序与资料。请从新应用启动并更新旧的桌面替身。\n"
        "默认资料仍在 ~/Library/Application Support/StarskyBrain。便携或自定义目录需另行核对。\n"
        "以后下载新版手动升级。请勿分享资料或含密钥的备份。\n", encoding="utf-8")
    suffix = "" if args.identity else "-UNSIGNED"
    dmg = out / f"Starsky-Knowledge-Brain-macOS-arm64-{version}{suffix}.dmg"
    if args.identity:
        run("codesign", "--timestamp", "--options", "runtime", "--sign", args.identity, app)
        run("codesign", "--verify", "--deep", "--strict", "--verbose=2", app)
    run("hdiutil", "create", "-srcfolder", stage, "-volname", "星空知识大脑 " + version,
        "-fs", "HFS+", "-format", "UDZO", dmg)
    if args.identity:
        run("codesign", "--timestamp", "--sign", args.identity, dmg)
        run("codesign", "--verify", "--strict", "--verbose=2", dmg)
    run("hdiutil", "verify", dmg)
    print(hashlib.sha256(dmg.read_bytes()).hexdigest(), dmg.name)


if __name__ == "__main__":
    main()
