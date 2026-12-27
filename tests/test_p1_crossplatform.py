"""星空本地知识大脑 · P1 双平台安装、数据目录隔离、启动器单实例/端口顺延与 macOS .app 沙盒实测套件。

安全保障：
- 所有测试严格限定在 pytest tmp_path / 独立沙盒目录，绝不读写 ~/Desktop、~/Applications 或 ~/Library/Application Support/StarskyBrain。
- 所有网络端口测试使用临时高位端口（不触碰 8765 预览服务）。
"""
from __future__ import annotations

import json
import os
import platform
import plistlib
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from PIL import Image

import app_paths
import doctor
import launcher_service
from scripts.build_icons import build_all_icons
from scripts.build_macos_app import build_macos_app

REPO_ROOT = Path(__file__).resolve().parent.parent


# ==============================================================================
# 1. app_paths.py 数据目录优先级（STARSKY_DATA_DIR > portable.flag > 系统标准目录）
# ==============================================================================


def test_app_paths_priority_and_crossplatform_defaults(tmp_path):
    fake_app = tmp_path / "app"
    fake_app.mkdir()
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    custom_env_dir = tmp_path / "env_data"

    # (1) 默认无 env、无 portable.flag -> 系统标准目录
    mac_dir, mac_mode = app_paths.resolve_data_dir(
        app_dir=fake_app, env={}, platform_name="darwin", home_dir=fake_home
    )
    assert mac_mode == "standard"
    assert mac_dir == (fake_home / "Library" / "Application Support" / "StarskyBrain").resolve()

    win_dir, win_mode = app_paths.resolve_data_dir(
        app_dir=fake_app,
        env={"LOCALAPPDATA": str(tmp_path / "WinLocalAppData")},
        platform_name="win32",
        home_dir=fake_home,
    )
    assert win_mode == "standard"
    assert str(win_dir).endswith("StarskyBrain")
    assert "WinLocalAppData" in str(win_dir)

    linux_dir, linux_mode = app_paths.resolve_data_dir(
        app_dir=fake_app,
        env={"XDG_DATA_HOME": str(tmp_path / "xdg")},
        platform_name="linux",
        home_dir=fake_home,
    )
    assert linux_mode == "standard"
    assert linux_dir == (tmp_path / "xdg" / "StarskyBrain").resolve()

    # (2) 存在 portable.flag -> 优先于系统标准目录
    (fake_app / app_paths.PORTABLE_FLAG_NAME).write_text("", encoding="utf-8")
    port_dir, port_mode = app_paths.resolve_data_dir(
        app_dir=fake_app, env={}, platform_name="darwin", home_dir=fake_home
    )
    assert port_mode == "portable"
    assert port_dir == fake_app.resolve()

    # (3) 设置 STARSKY_DATA_DIR -> 最高优先级，压过 portable.flag
    env_dir, env_mode = app_paths.resolve_data_dir(
        app_dir=fake_app,
        env={"STARSKY_DATA_DIR": str(custom_env_dir)},
        platform_name="darwin",
        home_dir=fake_home,
    )
    assert env_mode == "env"
    assert env_dir == custom_env_dir.resolve()


# ==============================================================================
# 2. doctor.py --json 健康检查与 uv.lock 零 PyMuPDF 合规检查
# ==============================================================================


def test_doctor_json_cli_and_uv_lock_compliance(tmp_path):
    sandbox_data = tmp_path / "doctor_data"
    res = subprocess.run(
        [sys.executable, str(REPO_ROOT / "doctor.py"), "--data-dir", str(sandbox_data), "--json"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert res.returncode == 0, res.stderr + res.stdout
    report = json.loads(res.stdout)
    assert report["ok"] is True
    assert report["python"]["supported"] is True
    assert report["dependencies"]["ok"] is True
    assert report["dependencies"]["missing"] == []
    assert report["license_compliance"]["compliant"] is True
    assert report["license_compliance"]["fitz_installed"] is False
    assert report["license_compliance"]["pymupdf_installed"] is False
    assert report["data_dir"]["writable"] is True
    assert report["data_dir"]["mode"] == "env"
    assert Path(report["data_dir"]["path"]).resolve() == sandbox_data.resolve()

    # 验证 uv.lock 存在且零 PyMuPDF / fitz
    lock_file = REPO_ROOT / "uv.lock"
    assert lock_file.exists()
    lock_text = lock_file.read_text(encoding="utf-8").lower()
    assert "pymupdf" not in lock_text
    assert 'name = "fitz"' not in lock_text


# ==============================================================================
# 3. 启动器：端口顺延与 runtime.json 安全读写清理
# ==============================================================================


def test_launcher_port_fallback_and_runtime_json_lifecycle(tmp_path):
    # 占用一个临时空闲端口，验证 pick_available_port 自动顺延
    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    occupied_port = blocker.getsockname()[1]
    try:
        picked = launcher_service.pick_available_port(occupied_port, max_span=30)
        assert picked != occupied_port
        assert 0 < (picked - occupied_port) % (65536 - 1024) < 30
    finally:
        blocker.close()

    # runtime.json 写入、读取、PID 守护清理与陈旧清理
    rt_file = tmp_path / "runtime.json"
    launcher_service.write_runtime_info(pid=999999, port=18888, url="http://127.0.0.1:18888", runtime_path=rt_file)
    info = launcher_service.read_runtime_info(rt_file)
    assert info["pid"] == 999999
    assert info["port"] == 18888

    # 不匹配的 expected_pid 不应误删 runtime.json
    assert launcher_service.cleanup_runtime_info(expected_pid=123456, runtime_path=rt_file) is False
    assert rt_file.exists()

    # 陈旧死进程 runtime.json 会被 find_existing_healthy_instance 自动识别并清理
    assert launcher_service.find_existing_healthy_instance(rt_file) is None
    assert not rt_file.exists()


# ==============================================================================
# 4. 图标构建管线 + macOS .app 沙盒组装（plutil / icns / xattr 无 quarantine）
# ==============================================================================


@pytest.mark.skipif(platform.system() != "Darwin", reason="macOS native .app & icns test")
def test_build_icons_and_macos_app_bundle_in_sandbox(tmp_path):
    icons_dir = tmp_path / "icons"
    apps_dir = tmp_path / "Apps"
    desktop_dir = tmp_path / "Desktop"
    data_dir = tmp_path / "Data"

    icon_res = build_all_icons(icons_dir, sync_root_ico=False)
    png_path = Path(icon_res["png"])
    ico_path = Path(icon_res["ico"])
    icns_path = Path(icon_res["icns"])
    assert png_path.exists() and ico_path.exists() and icns_path.exists()

    with Image.open(png_path) as im:
        assert im.size == (1024, 1024)
    assert icns_path.read_bytes()[:4] == b"icns"

    app_res = build_macos_app(
        project_dir=REPO_ROOT,
        apps_dir=apps_dir,
        desktop_dir=desktop_dir,
        create_desktop_icon=True,
        data_dir=data_dir,
        icon_icns=icns_path,
    )
    bundle = Path(app_res["app_bundle"])
    plist = Path(app_res["info_plist"])
    launcher = Path(app_res["launcher"])
    desktop_link = Path(app_res["desktop_link"])

    assert bundle.is_dir()
    assert plist.is_file()
    plist_info = plistlib.loads(plist.read_bytes())
    assert plist_info["CFBundleShortVersionString"] == launcher_service.APP_VERSION
    assert plist_info["LSUIElement"] is True
    assert launcher.is_file() and os.access(launcher, os.X_OK)
    assert "--detach" in launcher.read_text(encoding="utf-8")
    assert (bundle / "Contents" / "Resources" / "brain.icns").read_bytes()[:4] == b"icns"
    assert desktop_link.is_symlink()
    assert desktop_link.resolve() == bundle.resolve()

    # plutil -lint 必须通过
    lint = subprocess.run(["plutil", "-lint", str(plist)], capture_output=True, text=True)
    assert lint.returncode == 0, lint.stdout + lint.stderr

    # xattr 确认无 com.apple.quarantine 隔离属性
    xa = subprocess.run(["xattr", "-p", "com.apple.quarantine", str(bundle)], capture_output=True, text=True)
    assert xa.returncode != 0, f"Unexpected quarantine attribute: {xa.stdout}"


# ==============================================================================
# 5. 真实启动沙盒 .app/Contents/MacOS/launcher：端口顺延 + 单实例复用 + /api/shutdown 零残留
# ==============================================================================


@pytest.mark.skipif(platform.system() != "Darwin", reason="macOS native launcher E2E test")
def test_sandbox_macos_app_launcher_e2e_single_instance_and_shutdown(tmp_path):
    apps_dir = tmp_path / "Apps"
    desktop_dir = tmp_path / "Desktop"
    data_dir = tmp_path / "Data"
    data_dir.mkdir(parents=True, exist_ok=True)

    app_res = build_macos_app(
        project_dir=REPO_ROOT,
        apps_dir=apps_dir,
        desktop_dir=desktop_dir,
        create_desktop_icon=True,
        data_dir=data_dir,
        icon_icns=REPO_ROOT / "assets" / "brain.icns",
    )
    launcher_bin = app_res["launcher"]
    rt_file = data_dir / "runtime.json"

    # 先占住一个测试端口，验证 launcher 自动顺延到下一个空闲端口
    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    blocked_port = blocker.getsockname()[1]

    env = os.environ.copy()
    env["STARSKY_NO_GUI"] = "1"
    env["STARSKY_DATA_DIR"] = str(data_dir)

    proc = subprocess.Popen(
        [launcher_bin, "--no-browser", "--port", str(blocked_port)],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    orig_pid = None
    try:
        # 0. .app launcher 默认走 --detach 模式，必须在交接后台服务后迅速退出 0，绝不滞留 LaunchServices
        launcher_exit = proc.wait(timeout=15)
        assert launcher_exit == 0, (
            f"Launcher exited with {launcher_exit}: "
            f"{proc.stderr.read().decode('utf-8', errors='ignore')}"
        )

        # 1. 等待 runtime.json 生成且 /api/system_info 返回 200
        runtime = None
        client = httpx.Client(trust_env=False, timeout=2.0)
        try:
            for _ in range(50):
                if rt_file.exists():
                    runtime = launcher_service.read_runtime_info(rt_file)
                    if runtime and runtime.get("url"):
                        try:
                            r = client.get(runtime["url"].rstrip("/") + "/api/system_info")
                            if r.status_code == 200:
                                break
                        except Exception:
                            pass
                time.sleep(0.2)
            else:
                raise AssertionError("Detached sandbox service did not become ready in time")

            assert runtime is not None
            actual_port = int(runtime["port"])
            orig_pid = int(runtime["pid"])
            assert actual_port != blocked_port, "Should have fallen back past occupied port"
            assert orig_pid != proc.pid, "Service must run detached from the short-lived .app launcher"
            assert launcher_service.is_pid_alive(orig_pid)

            # 2. 二次运行同一个 .app launcher：应直接复用已有健康实例并迅速退出，不重复起进程
            second = subprocess.run(
                [launcher_bin, "--no-browser", "--port", str(blocked_port)],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            assert second.returncode == 0, second.stderr
            runtime_after_second = launcher_service.read_runtime_info(rt_file)
            assert runtime_after_second["pid"] == orig_pid
            assert runtime_after_second["port"] == actual_port

            # 3. 调用 /api/shutdown：服务优雅退出、零僵尸进程、runtime.json 已清理
            shut = client.post(runtime["url"].rstrip("/") + "/api/shutdown")
            assert shut.status_code == 200
        finally:
            client.close()

        for _ in range(40):
            if not launcher_service.is_pid_alive(orig_pid):
                break
            time.sleep(0.2)
        assert not launcher_service.is_pid_alive(orig_pid)
        assert not rt_file.exists(), "runtime.json should be cleaned up on shutdown"
    finally:
        blocker.close()
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except Exception:
                proc.kill()
        if orig_pid and launcher_service.is_pid_alive(orig_pid):
            try:
                os.kill(orig_pid, 15)
            except OSError:
                pass


def test_parse_args_ignores_macos_psn_and_supports_detach():
    args = launcher_service.parse_args(["-psn_0_1234567", "--detach", "--no-browser", "--port", "18765"])
    assert args.detach is True
    assert args.foreground is False
    assert args.no_browser is True
    assert args.port == 18765


@pytest.mark.skipif(platform.system() != "Darwin", reason="macOS LaunchServices open regression test")
def test_macos_launchservices_repeated_open_never_hangs(tmp_path):
    """通过真实 macOS `open -W`（LaunchServices）连续三次拉起沙盒 .app，验证永不触发 not responding。"""
    apps_dir = tmp_path / "Apps"
    desktop_dir = tmp_path / "Desktop"
    data_dir = tmp_path / "Data"
    data_dir.mkdir(parents=True, exist_ok=True)
    test_bundle_id = f"com.starsky.local-knowledge-brain.test.{os.getpid()}.{int(time.time())}"

    # 找一个空闲高位端口
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        test_port = s.getsockname()[1]

    app_res = build_macos_app(
        project_dir=REPO_ROOT,
        apps_dir=apps_dir,
        desktop_dir=desktop_dir,
        create_desktop_icon=True,
        data_dir=data_dir,
        app_name="星空知识大脑沙盒回归",
        icon_icns=REPO_ROOT / "assets" / "brain.icns",
        bundle_id=test_bundle_id,
    )
    desktop_link = Path(app_res["desktop_link"])
    rt_file = data_dir / "runtime.json"
    service_pid = None

    try:
        # 连续 3 次经由 LaunchServices (`open -W`) 打开桌面软链：冷启动 + 2 次热重开
        for attempt in range(1, 4):
            res = subprocess.run(
                ["open", "-W", str(desktop_link), "--args", "--no-browser", "--port", str(test_port)],
                capture_output=True,
                text=True,
                timeout=15,
            )
            assert res.returncode == 0, f"Launch #{attempt} via open failed: {res.stderr}"

            # 等待后台服务健康就绪
            runtime = None
            with httpx.Client(trust_env=False, timeout=2.0) as client:
                for _ in range(50):
                    if rt_file.exists():
                        runtime = launcher_service.read_runtime_info(rt_file)
                        if runtime and runtime.get("url"):
                            try:
                                hr = client.get(runtime["url"].rstrip("/") + "/api/health")
                                if hr.status_code == 200 and hr.json().get("ok") is True:
                                    assert hr.json().get("version") == launcher_service.APP_VERSION
                                    break
                            except Exception:
                                pass
                    time.sleep(0.2)
                else:
                    raise AssertionError(f"Detached service not healthy after open #{attempt}")

            assert runtime is not None
            if service_pid is None:
                service_pid = int(runtime["pid"])
                # 脱离后台进程绝不能继承宿主编排器监管环境变量（如 ORCA_PROVIDER_TREE），
                # 否则宿主工作会话退出时可能误杀用户长期运行的服务进程。
                ps_env = subprocess.run(
                    ["ps", "eww", "-p", str(service_pid)],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                assert "ORCA_PROVIDER_TREE=" not in ps_env.stdout, (
                    f"Detached service leaked ORCA_PROVIDER_TREE:\n{ps_env.stdout}"
                )
                assert "ANTIGRAVITY_AGENT=" not in ps_env.stdout, (
                    f"Detached service leaked ANTIGRAVITY_AGENT:\n{ps_env.stdout}"
                )
            else:
                assert int(runtime["pid"]) == service_pid, "Repeated open must reuse the same service PID"

            # 确认 LaunchServices 与 launchctl 中都没有滞留活着的 .app 进程
            lc_list = subprocess.run(
                ["launchctl", "list"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            assert test_bundle_id not in lc_list.stdout, (
                f"Lingering launchctl app job after open #{attempt}"
            )
            ls_list = subprocess.run(
                ["lsappinfo", "list"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            assert f"pid = {service_pid} " not in ls_list.stdout, (
                f"Detached service PID {service_pid} must not remain registered in LaunchServices"
            )
            if test_bundle_id in ls_list.stdout:
                idx = ls_list.stdout.index(test_bundle_id)
                chunk = ls_list.stdout[idx : idx + 500]
                for ln in chunk.splitlines():
                    if "pid = " in ln:
                        ls_pid = int(ln.split("pid = ", 1)[1].split()[0])
                        assert not launcher_service.is_pid_alive(ls_pid), (
                            f"Lingering live .app launcher PID {ls_pid} in LaunchServices after open #{attempt}"
                        )
                        break

        # 确认第 2、3 次通过 LaunchServices 打开时都真实重新执行了 launcher 并复用了后台服务
        debug_log = (data_dir / "launcher_debug.log").read_text(encoding="utf-8")
        assert debug_log.count("Reusing existing healthy instance") >= 2, (
            f"Expected repeated LaunchServices opens to re-invoke launcher and reuse instance:\n{debug_log}"
        )

        # 收尾：优雅停止沙盒后台服务
        assert runtime is not None
        with httpx.Client(trust_env=False, timeout=2.0) as client:
            shut = client.post(runtime["url"].rstrip("/") + "/api/shutdown")
            assert shut.status_code == 200
        for _ in range(40):
            if service_pid and not launcher_service.is_pid_alive(service_pid):
                break
            time.sleep(0.2)
        assert service_pid and not launcher_service.is_pid_alive(service_pid)
        assert not rt_file.exists()
    finally:
        if service_pid and launcher_service.is_pid_alive(service_pid):
            try:
                os.kill(service_pid, 15)
            except OSError:
                pass


# ==============================================================================
# 6. install-macos.command & uninstall-macos.command 语法与沙盒闭环测试 + Windows 脚本静态校验
# ==============================================================================


@pytest.mark.skipif(platform.system() != "Darwin", reason="macOS shell scripts test")
def test_macos_install_and_uninstall_scripts_in_sandbox(tmp_path):
    install_sh = REPO_ROOT / "install-macos.command"
    uninstall_sh = REPO_ROOT / "uninstall-macos.command"

    assert os.access(install_sh, os.X_OK)
    assert os.access(uninstall_sh, os.X_OK)

    for sh in (install_sh, uninstall_sh):
        chk = subprocess.run(["bash", "-n", str(sh)], capture_output=True, text=True)
        assert chk.returncode == 0, f"{sh.name}: {chk.stderr}"

    sb_apps = tmp_path / "SandboxApps"
    sb_desk = tmp_path / "SandboxDesktop"
    sb_data = tmp_path / "SandboxData"

    # 运行沙盒安装（--skip-model --skip-sync 复用已有 .venv，绝不触碰真实目录）
    inst = subprocess.run(
        [
            str(install_sh),
            "--skip-model",
            "--skip-sync",
            "--non-interactive",
            "--apps-dir",
            str(sb_apps),
            "--desktop-dir",
            str(sb_desk),
            "--data-dir",
            str(sb_data),
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert inst.returncode == 0, inst.stdout + inst.stderr
    assert (sb_apps / "星空知识大脑.app").is_dir()
    assert (sb_desk / "星空知识大脑.app").is_symlink()

    # 写入用户便签数据，验证默认卸载绝不删除用户数据
    sb_data.mkdir(parents=True, exist_ok=True)
    user_notes = sb_data / "notes.json"
    user_notes.write_text('[{"title":"不能被卸载删掉"}]', encoding="utf-8")

    uninst = subprocess.run(
        [
            str(uninstall_sh),
            "--yes",
            "--apps-dir",
            str(sb_apps),
            "--desktop-dir",
            str(sb_desk),
            "--data-dir",
            str(sb_data),
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert uninst.returncode == 0, uninst.stdout + uninst.stderr
    assert not (sb_apps / "星空知识大脑.app").exists()
    assert not (sb_desk / "星空知识大脑.app").exists()
    assert user_notes.exists(), "Default uninstall must preserve user data directory!"


def test_windows_scripts_and_install_docs_static_checks():
    inst_bytes = (REPO_ROOT / "install-windows.cmd").read_bytes()
    uninst_bytes = (REPO_ROOT / "uninstall-windows.cmd").read_bytes()
    ps1_bytes = (REPO_ROOT / "scripts" / "create_windows_shortcut.ps1").read_bytes()

    # Windows cmd.exe 在 chcp 65001 下要求 CRLF；PowerShell 5.1 含中文脚本要求 UTF-8 BOM
    assert b"\r\n" in inst_bytes and b"\n" not in inst_bytes.replace(b"\r\n", b"")
    assert b"\r\n" in uninst_bytes and b"\n" not in uninst_bytes.replace(b"\r\n", b"")
    assert ps1_bytes.startswith(b"\xef\xbb\xbf")

    win_inst = inst_bytes.decode("utf-8")
    win_uninst = uninst_bytes.decode("utf-8")
    win_ps1 = ps1_bytes.decode("utf-8-sig")
    doc_md = (REPO_ROOT / "docs" / "INSTALL_WIN_MAC.md").read_text(encoding="utf-8")

    # 校验 .cmd 的 if/for 括号块内部不存在未转义的 ASCII ')'（防止 cmd.exe 报 "... was unexpected at this time."）
    for name, content in (("install-windows.cmd", win_inst), ("uninstall-windows.cmd", win_uninst)):
        depth = 0
        for lineno, raw_line in enumerate(content.splitlines(), 1):
            line = raw_line.strip()
            if not line or line.upper().startswith("REM ") or line.startswith("::"):
                continue
            if line == ")" or line.startswith(") else (") or line.startswith(") ELSE ("):
                depth = max(0, depth - 1)
                if line.endswith("("):
                    depth += 1
                continue
            if line.endswith("("):
                depth += 1
                continue
            if depth > 0:
                cleaned = line.replace("^)", "")
                assert ")" not in cleaned, f"{name}:{lineno} has unescaped ')' inside cmd block: {line}"
        assert depth == 0, f"{name} has unbalanced cmd parentheses (depth={depth})"

    assert "uv" in win_inst and "create_windows_shortcut.ps1" in win_inst
    assert "pythonw.exe" in win_ps1 and "launcher_service.py" in win_ps1 and "brain.ico" in win_ps1
    assert "WScript.Shell" in win_ps1 and "CreateShortcut" in win_ps1
    assert "%LOCALAPPDATA%\\StarskyBrain" in win_uninst and "--purge-data" in win_uninst
    assert "macOS 已本机实测" in doc_md and "Windows 待真机验收" in doc_md
    assert "Gatekeeper" in doc_md and "SmartScreen" in doc_md and "TCC" in doc_md

def test_high_ports_preserve_requested_start_and_wrap(monkeypatch):
    monkeypatch.setattr(launcher_service, "is_port_in_use", lambda p, host: p in {65368, 65534, 65535})
    assert launcher_service.pick_available_port(65368, 2) == 65369
    assert launcher_service.pick_available_port(65534, 3) == 1024
    with pytest.raises(RuntimeError):
        launcher_service.pick_available_port(65534, 2)


@pytest.mark.skipif(platform.system() != "Darwin", reason="macOS system Bash")
def test_default_macos_prefetch_without_data_override(tmp_path):
    # Run the actual default model step without contacting a model host.
    root = tmp_path / "fresh"
    python = root / ".venv/bin/python"
    python.parent.mkdir(parents=True)
    python.symlink_to(sys.executable)
    installer = root / "install-macos.command"
    installer.write_bytes((REPO_ROOT / installer.name).read_bytes())
    (root / "prefetch_model.py").write_text(
        "from pathlib import Path\nPath('attempted').touch()\nraise SystemExit(2)\n"
    )
    (root / "scripts").mkdir()
    for filename in ("scripts/build_icons.py", "scripts/build_macos_app.py", "doctor.py"):
        (root / filename).write_text("pass\n")
    env = dict(os.environ, HOME=str(tmp_path))
    env.pop("STARSKY_DATA_DIR", None)
    result = subprocess.run(
        ["/bin/bash", str(installer), "--skip-sync", "--non-interactive"],
        cwd=root, env=env, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert (root / "attempted").exists() and "[5/5]" in result.stdout


def test_other_version_does_not_reuse_or_replace_runtime(tmp_path, monkeypatch):
    runtime = tmp_path / "runtime.json"
    pid = os.getpid()
    launcher_service.write_runtime_info(pid, 18765, "http://127.0.0.1:18765", runtime)
    before = runtime.read_bytes()

    def health(self, url):
        return httpx.Response(200, json={
            "ok": True, "app": "starsky-knowledge-brain", "pid": pid, "version": "0.6.2",
        })

    monkeypatch.setattr(httpx.Client, "get", health)
    with pytest.raises(launcher_service.VersionConflict, match="停止本地服务"):
        launcher_service.find_existing_healthy_instance(runtime)
    assert runtime.read_bytes() == before


def test_build_detached_env_strips_orchestrator_vars():
    sample = {
        "PATH": "/usr/bin:/bin",
        "HOME": "/tmp/starsky-home",
        "STARSKY_DATA_DIR": "/tmp/starsky",
        "ORCA_PROVIDER_TREE": "deadbeef1234",
        "ORCA_AGENT_SESSION_ID": "sess-1",
        "ANTIGRAVITY_AGENT": "1",
        "ANTIGRAVITY_CONVERSATION_ID": "conv-1",
    }
    cleaned = launcher_service._build_detached_env(sample)
    assert cleaned == {
        "PATH": "/usr/bin:/bin",
        "HOME": "/tmp/starsky-home",
        "STARSKY_DATA_DIR": "/tmp/starsky",
    }


def test_pick_folder_native_macos_activates_and_handles_cancel_or_signal(monkeypatch):
    import security_utils

    calls = []
    monkeypatch.setattr(security_utils.platform, "system", lambda: "Darwin")

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return subprocess.CompletedProcess(cmd, 0, stdout="/tmp/starsky-docs/\n", stderr="")

    monkeypatch.setattr(security_utils.subprocess, "run", fake_run)
    ok, chosen, msg = security_utils.pick_folder_native("选择资料目录")
    assert ok is True
    assert chosen == "/tmp/starsky-docs"
    assert msg == "已选择文件夹"
    assert calls[0][0][:4] == ["osascript", "-e", "tell current application to activate", "-e"]
    assert calls[0][1]["timeout"] == 300

    # 用户取消 (-128)
    monkeypatch.setattr(
        security_utils.subprocess,
        "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="execution error: User canceled. (-128)"),
    )
    ok, chosen, msg = security_utils.pick_folder_native()
    assert (ok, chosen, msg) == (False, "", "已取消选择文件夹")

    # 进程被外部信号关闭 (returncode < 0)
    monkeypatch.setattr(
        security_utils.subprocess,
        "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, -15, stdout="", stderr=""),
    )
    ok, chosen, msg = security_utils.pick_folder_native()
    assert (ok, chosen, msg) == (False, "", "目录选择器窗口已关闭，请重试")


def test_index_html_autofill_and_pick_folder_timeout_guards():
    html = (REPO_ROOT / "index.html").read_text(encoding="utf-8")
    assert 'id="noteSearchInput" placeholder="搜索便签标题、正文或标签..." autocomplete="off"' in html
    assert 'id="historySearchInput" placeholder="筛选历史检索词或分类..." autocomplete="off"' in html
    assert 'id="cfgApiBase" placeholder="https://api.deepseek.com/v1" autocomplete="off"' in html
    assert 'id="cfgApiKey" placeholder="留空表示保持原有密钥" autocomplete="new-password"' in html
    assert '(url === "/api/pick_folder" || url === "/api/export/pick_dir") ? 360000' in html
    assert "let pickingFolder = false;" in html
