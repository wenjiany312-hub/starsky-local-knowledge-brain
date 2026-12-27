"""Exercise the external package against real history in disposable installations."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from scripts.recovery import recover

ROOT = Path(__file__).resolve().parents[1]
PREVIOUS = "350d57e62df3ae21a9b494953430e126dddda07e"


def command(root, *args):
    return subprocess.check_output(args, cwd=root, encoding="utf-8").strip()


@pytest.mark.parametrize("patch", [False, True])
def test_external_rescue(tmp_path, patch, monkeypatch):
    if not (ROOT / ".git").exists() or command(ROOT, "git", "rev-parse", "--is-shallow-repository") == "true":
        pytest.skip("Requires full repository history")
    install = tmp_path / "Starsky 大脑"
    package = tmp_path / "rescue"
    shutil.copytree(ROOT / "scripts/recovery", package)
    helper = package / "recover.py"
    head = command(ROOT, "git", "rev-parse", "HEAD")
    helper.write_text(helper.read_text(encoding="utf-8").replace("@PATCH_SHA@", head), encoding="utf-8")
    target = head if patch else PREVIOUS
    old = ("9f506c6e8097420afa20d319c710e793e8ea7fd0" if head != "9f506c6e8097420afa20d319c710e793e8ea7fd0" else "4250131ea900c35524e77ac730c6b828dffa01ad") if patch else "3bd062ad5a13848feb2dda489a61243e5bb17009"
    assert old in recover.OLD
    command(tmp_path, "git", "clone", "--no-checkout", str(ROOT), str(install))

    def git(*args):
        return command(install, "git", *args)

    git("checkout", "-B", "main", old)
    git("update-ref", "refs/remotes/origin/main", target)
    command(install, "uv", "sync", "--offline", "--frozen", "--python", "3.12")
    with pytest.raises(RuntimeError, match="来源"):
        recover.recover(install)
    git("remote", "set-url", "origin", "https://github.com/" + "wenjiany312-hub/starsky-local-knowledge-brain.git")
    with pytest.raises(RuntimeError):
        recover.recover(install / "scripts")
    git("update-ref", "refs/remotes/origin/main", old)
    with pytest.raises(RuntimeError, match="缓存"):
        recover.recover(install)
    git("update-ref", "refs/remotes/origin/main", target)
    if not patch:
        original = subprocess.run
        calls = []

        def fail_first_sync(args, **kw):
            if "sync" in args:
                calls.append(args)
                if len(calls) == 1:
                    raise subprocess.CalledProcessError(1, args)
            return original(args, **kw)

        with monkeypatch.context() as context:
            context.setattr(subprocess, "run", fail_first_sync)
            with pytest.raises(RuntimeError, match="已恢复原版本"):
                recover.recover(install)
        assert len(calls) == 2
        assert git("rev-parse", "HEAD") == old
    args = ["cmd.exe", "/d", "/c", "Recover.cmd"] if os.name == "nt" else [sys.executable, "-I", "recover.py"]
    subprocess.run(args, cwd=package, input=str(install) + "\n\n", encoding="utf-8", check=True, timeout=180)
    assert git("rev-parse", "HEAD") == target
    assert git("symbolic-ref", "HEAD") == "refs/heads/main"
    assert not git("status", "--porcelain")
