"""星空本地知识大脑 · 发布前自动化安全、隐私与开源合规审计脚本 (scripts/pre_release_audit.py)。

扫描当前仓库所有 Git 跟踪文件，自动阻断：
1. 敏感配置文件入库（config.ini / .env / .env.* / *.pem / *.key）；
2. 私钥头（-----BEGIN ... PRIVATE KEY-----）与疑似真实 API Key（放行明确脱敏占位符与测试夹具）；
3. 个人绝对路径泄露（如 /Users/<真实用户名>/、外部挂载磁盘路径等，放行通用示例占位名）；
4. 任何 PyMuPDF / fitz 导入或依赖声明（零 AGPL-3.0 传染风险）；
5. 必选开源治理文件完整性与 .github/workflows/ci.yml YAML 合法性。
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent

REQUIRED_GOVERNANCE_FILES = [
    "LICENSE",
    "README.md",
    "CONTRIBUTING.md",
    "SECURITY.md",
    "CHANGELOG.md",
    "THIRD_PARTY_LICENSES.md",
    "config.example.ini",
    ".gitignore",
    ".github/workflows/ci.yml",
]

FORBIDDEN_TRACKED_BASENAMES = {
    "config.ini",
    ".env",
    "chat_history.json",
    "notes.json",
    "runtime.json",
    "launcher_debug.log",
}

TEXT_EXTENSIONS = {
    ".py", ".js", ".html", ".htm", ".css", ".md", ".txt", ".ini", ".toml", ".yaml",
    ".yml", ".json", ".jsonl", ".csv", ".cmd", ".bat", ".ps1", ".command", ".sh",
    ".lock", ".gitignore", "",
}

PRIVATE_KEY_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
CLOUD_SECRET_PATTERNS: List[Tuple[str, re.Pattern[str]]] = [
    ("OpenAI/DeepSeek-style key", re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_\-]{20,}\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}\b")),
    ("GitHub token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{25,}\b")),
    ("Slack token", re.compile(r"\bxox[baprs]-[0-9A-Za-z\-]{15,}\b")),
    ("AWS Access Key ID", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
]

SAFE_PLACEHOLDER_MARKERS = (
    "synthetic",
    "demo",
    "mock",
    "placeholder",
    "example",
    "your-api-key",
    "your_api_key",
    "ultra-secret-do-not-leak",
    "openrouter-secret",
    "real-looking-test-key",
    "xxxx",
)

# 个人本机绝对路径检测（放行文档通用占位用户名）
MAC_USER_PATH_RE = re.compile(r"/Users/([A-Za-z0-9._\-]+)/")
ALLOWED_PLACEHOLDER_MAC_USERS = {"name", "username", "user", "yourname", "your_name", "alice", "bob", "example"}
EXTERNAL_DISK_RE = re.compile(r"/Volumes/Tool\s+Disk", re.IGNORECASE)
WIN_PERSONAL_PATH_RE = re.compile(r"[A-Za-z]:\\Users\\([A-Za-z0-9._\-]+)\\")
ALLOWED_PLACEHOLDER_WIN_USERS = {"name", "username", "user", "yourname", "your_name", "example"}

PYMUPDF_IMPORT_RE = re.compile(r"^\s*(?:import|from)\s+(?:fitz|pymupdf)\b", re.MULTILINE | re.IGNORECASE)
DEP_MANIFEST_FILES = {"pyproject.toml", "requirements.txt", "uv.lock"}


def _list_git_tracked_files(repo_root: Path) -> List[str]:
    res = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=str(repo_root),
        capture_output=True,
        check=True,
    )
    raw = res.stdout.decode("utf-8", errors="ignore")
    return [p for p in raw.split("\x00") if p]


def _is_likely_text(path: Path) -> bool:
    if path.name in {"LICENSE", ".gitignore", "Dockerfile"}:
        return True
    return path.suffix.lower() in TEXT_EXTENSIONS


def scan_text_for_findings(rel_path: str, text: str) -> List[Dict[str, str]]:
    """对单个文本文件内容执行安全、隐私与合规扫描，返回违规列表。"""
    findings: List[Dict[str, str]] = []
    norm_rel = rel_path.replace("\\", "/")

    # 1. 私钥 PEM 块
    if PRIVATE_KEY_RE.search(text):
        findings.append({"rule": "private_key", "file": norm_rel, "detail": "检测到私钥头 (PRIVATE KEY)"})

    # 2. 疑似真实 API Key（放行显式测试/示例占位符）
    for label, pat in CLOUD_SECRET_PATTERNS:
        for m in pat.finditer(text):
            token = m.group(0)
            low = token.lower()
            if any(marker in low for marker in SAFE_PLACEHOLDER_MARKERS):
                continue
            findings.append(
                {
                    "rule": "secret_key",
                    "file": norm_rel,
                    "detail": f"检测到疑似真实密钥 ({label}): {token[:8]}...",
                }
            )

    # 3. 本机个人路径泄露（放行测试文件本身对审计规则的负样本测试除外）
    if norm_rel != "tests/test_p3_release_audit.py":
        for m in MAC_USER_PATH_RE.finditer(text):
            uname = m.group(1)
            if uname.lower() not in ALLOWED_PLACEHOLDER_MAC_USERS:
                findings.append(
                    {
                        "rule": "personal_path",
                        "file": norm_rel,
                        "detail": f"检测到个人 macOS 主目录路径：/Users/{uname}/",
                    }
                )
        if EXTERNAL_DISK_RE.search(text):
            findings.append(
                {
                    "rule": "personal_path",
                    "file": norm_rel,
                    "detail": "检测到本机外部挂载卷绝对路径",
                }
            )
        for m in WIN_PERSONAL_PATH_RE.finditer(text):
            uname = m.group(1)
            if uname.lower() not in ALLOWED_PLACEHOLDER_WIN_USERS:
                findings.append(
                    {
                        "rule": "personal_path",
                        "file": norm_rel,
                        "detail": f"检测到个人 Windows 用户目录路径：Users\\{uname}\\",
                    }
                )

    # 4. 零 PyMuPDF / fitz 合规检查
    if norm_rel in DEP_MANIFEST_FILES:
        low_txt = text.lower()
        if "pymupdf" in low_txt or 'name = "fitz"' in low_txt or re.search(r"^\s*fitz\b", low_txt, re.MULTILINE):
            findings.append(
                {
                    "rule": "forbidden_agpl_dep",
                    "file": norm_rel,
                    "detail": "依赖清单中发现禁止的 PyMuPDF / fitz (AGPL-3.0)",
                }
            )
    elif norm_rel.endswith(".py") and norm_rel != "tests/test_p3_release_audit.py":
        if PYMUPDF_IMPORT_RE.search(text):
            findings.append(
                {
                    "rule": "forbidden_agpl_import",
                    "file": norm_rel,
                    "detail": "Python 源码中发现禁止的 PyMuPDF / fitz 导入",
                }
            )

    return findings


def run_audit(repo_root: Path = REPO_ROOT, tracked_files: Optional[List[str]] = None) -> Dict[str, Any]:
    repo_root = Path(repo_root).resolve()
    files = tracked_files if tracked_files is not None else _list_git_tracked_files(repo_root)
    violations: List[Dict[str, str]] = []

    # 1. 必选开源治理文件检查
    missing_gov: List[str] = []
    for req in REQUIRED_GOVERNANCE_FILES:
        p = repo_root / req
        if not p.is_file() or p.stat().st_size == 0:
            missing_gov.append(req)
            violations.append({"rule": "missing_governance_file", "file": req, "detail": f"缺少必选开源治理文件或文件为空：{req}"})

    # 2. LICENSE 必须为 MIT
    lic_path = repo_root / "LICENSE"
    if lic_path.is_file():
        lic_txt = lic_path.read_text(encoding="utf-8", errors="ignore")
        if "MIT License" not in lic_txt:
            violations.append({"rule": "license_mismatch", "file": "LICENSE", "detail": "LICENSE 未声明 MIT License"})

    # 3. CI Workflow YAML 合法性检查
    ci_path = repo_root / ".github" / "workflows" / "ci.yml"
    if ci_path.is_file():
        try:
            ci_obj = yaml.safe_load(ci_path.read_text(encoding="utf-8"))
            if not isinstance(ci_obj, dict) or "jobs" not in ci_obj:
                violations.append({"rule": "invalid_ci_yaml", "file": ".github/workflows/ci.yml", "detail": "CI YAML 缺少 jobs 字段"})
        except Exception as e:
            violations.append({"rule": "invalid_ci_yaml", "file": ".github/workflows/ci.yml", "detail": f"CI YAML 解析失败：{e}"})

    # 4. 扫描全部 Git 跟踪文件
    scanned_count = 0
    for rel in files:
        norm_rel = rel.replace("\\", "/")
        base = Path(norm_rel).name
        if base in FORBIDDEN_TRACKED_BASENAMES or base.startswith(".env.") or base.endswith((".pem", ".key")):
            violations.append({"rule": "forbidden_tracked_file", "file": norm_rel, "detail": f"禁止将敏感/运行态文件纳入 Git 跟踪：{norm_rel}"})
            continue

        fp = repo_root / norm_rel
        if not fp.is_file() or not _is_likely_text(fp):
            continue
        try:
            raw = fp.read_bytes()
            if b"\x00" in raw[:4096]:
                continue
            text = raw.decode("utf-8", errors="ignore")
        except OSError:
            continue

        scanned_count += 1
        violations.extend(scan_text_for_findings(norm_rel, text))

    return {
        "ok": len(violations) == 0,
        "repo_root": str(repo_root),
        "tracked_files_count": len(files),
        "scanned_text_files": scanned_count,
        "missing_governance_files": missing_gov,
        "violations_count": len(violations),
        "violations": violations,
    }


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass

    parser = argparse.ArgumentParser(description="星空本地知识大脑发布前安全与开源合规审计")
    parser.add_argument("--repo-root", type=str, default=str(REPO_ROOT), help="待审计仓库根目录")
    parser.add_argument("--json", action="store_true", help="输出 JSON 格式审计报告")
    args = parser.parse_args(argv)

    report = run_audit(Path(args.repo_root))
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print("=" * 66)
        print("星空本地知识大脑 · 发布前安全与开源合规审计 (pre_release_audit.py)")
        print("=" * 66)
        print(f"已跟踪文件数：{report['tracked_files_count']} | 已扫描文本文件：{report['scanned_text_files']}")
        if report["ok"]:
            print("[PASS] 0 违规！开源治理、零密钥泄露、零个人路径泄露与零 AGPL 依赖全部通过。")
        else:
            print(f"[FAIL] 发现 {report['violations_count']} 项阻断违规：")
            for v in report["violations"]:
                print(f"  - [{v['rule']}] {v['file']}: {v['detail']}")
        print("=" * 66)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
