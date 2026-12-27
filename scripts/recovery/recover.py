"""External offline rescue for an existing Starsky 0.6.0-0.6.2 Git installation."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

OLD = {
    "4250131ea900c35524e77ac730c6b828dffa01ad",  # v0.6.0
    "3bd062ad5a13848feb2dda489a61243e5bb17009",  # v0.6.0
    "350d57e62df3ae21a9b494953430e126dddda07e",  # v0.6.1
    "31e116eb08d7ebcfaee3d0707e61f8f2e0582267",  # v0.6.2
    "9f506c6e8097420afa20d319c710e793e8ea7fd0",  # v0.6.2
}
TARGETS = {
    "350d57e62df3ae21a9b494953430e126dddda07e",  # v0.6.1
    "31e116eb08d7ebcfaee3d0707e61f8f2e0582267",  # v0.6.2
    "9f506c6e8097420afa20d319c710e793e8ea7fd0",  # v0.6.2
    "28a15e5a2ba32b65c6e2ac7e2f1b33d86a08079c",  # v0.7.0
    "fced8dbafea5310782889d767c86378569f89df8",  # v0.7.1
    "@PATCH_SHA@",                                # v0.7.2
}
ORIGINS = {prefix + "wenjiany312-hub/starsky-local-knowledge-brain" + suffix
           for prefix in ("https://github.com/", "git@github.com:", "ssh://git@github.com/")
           for suffix in ("", ".git")}


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def recover(path):
    require(path.is_absolute(), "请提供安装目录的完整路径。")
    root = path.resolve(strict=True)
    require(not Path(__file__).resolve().is_relative_to(root), "请把恢复工具移到安装目录之外。")
    for name in (".git", ".venv"):
        folder = root / name
        require(folder.is_dir() and folder.resolve() == folder, "请选择包含原始 .git 和 .venv 的安装根目录。")
    for name in ("launcher_service.py", "updater.py", "install-windows.cmd", "uv.lock", "pyproject.toml"):
        require((root / name).is_file(), "安装文件不完整。")
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("GIT_", "UV_", "VIRTUAL_ENV"))}
    env.update(GIT_NO_REPLACE_OBJECTS="1", GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="",
               UV_PROJECT_ENVIRONMENT=str(root / ".venv"))
    git, uv = shutil.which("git"), shutil.which("uv")
    require(git and uv, "需要 Git 和 uv。")

    def run(*args):
        return subprocess.run(args, cwd=root, env=env, check=True, stdout=subprocess.PIPE,
                              encoding="utf-8", timeout=180).stdout.strip()

    def g(*args):
        return run(git, "-c", "core.hooksPath=" + str(root / ".git" / "HEAD"), *args)

    def verify():
        require(Path(g("rev-parse", "--show-toplevel")).resolve() == root and
                Path(g("rev-parse", "--absolute-git-dir")).resolve() == root / ".git", "安装路径不匹配。")
        origin = g("remote", "get-url", "--all", "origin")
        require(origin in ORIGINS and origin == g("config", "--get-all", "remote.origin.url"), "来源不匹配。")
        require(g("symbolic-ref", "HEAD") == "refs/heads/main", "仅支持 main 分支。")
        require(not g("status", "--porcelain", "-uall", "--ignore-submodules=none"), "有本地改动，已停止。")
        return g("rev-parse", "--verify", "HEAD")

    def sync():
        run(uv, "--no-config", "sync", "--offline", "--frozen", "--no-python-downloads")

    before = verify()
    require(before in OLD, "仅支持指定的 v0.6.0 / v0.6.1 / v0.6.2 安装。")
    target = g("rev-parse", "--verify", "refs/remotes/origin/main")
    require(target in TARGETS and target != before and g("cat-file", "-t", target) == "commit", "没有匹配的已缓存版本，请先检查更新。")
    g("merge-base", "--is-ancestor", before, target)
    require(verify() == before, "本地状态变化。")
    g("merge", "--ff-only", "--no-overwrite-ignore", target)
    try:
        require(verify() == target, "快进后校验失败。")
        sync()
        require(verify() == target, "依赖同步后校验失败。")
    except Exception:
        require(verify() == target, "状态异常，请人工检查，未强制覆盖。")
        g("reset", "--keep", before)
        require(verify() == before, "代码回退校验失败。")
        print("代码已回退，正在恢复原依赖。")
        sync()
        raise RuntimeError("依赖同步失败，已恢复原版本。") from None
    print("恢复成功，请重新启动知识大脑。", target)


if __name__ == "__main__":
    try:
        recover(Path(input("请先完全退出知识大脑，粘贴安装文件夹完整路径并按回车 > ").strip().strip('"')))
    except (RuntimeError, OSError, subprocess.SubprocessError, EOFError) as exc:
        print("恢复未完成。", exc)
        sys.exit(1)
