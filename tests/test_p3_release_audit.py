"""星空本地知识大脑 · P3 开源治理完整性、双平台 CI 与发布前安全审计测试套件。"""
from __future__ import annotations

from pathlib import Path

import yaml

from scripts import pre_release_audit

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_live_repository_passes_pre_release_audit():
    report = pre_release_audit.run_audit(REPO_ROOT)
    assert report["ok"] is True, f"Audit failed with violations: {report['violations']}"
    assert report["violations_count"] == 0
    assert report["missing_governance_files"] == []
    assert report["scanned_text_files"] >= 20


def test_ci_workflow_covers_macos_and_windows():
    ci_file = REPO_ROOT / ".github" / "workflows" / "ci.yml"
    assert ci_file.is_file()
    data = yaml.safe_load(ci_file.read_text(encoding="utf-8"))
    verify_job = data["jobs"]["verify"]
    os_matrix = verify_job["strategy"]["matrix"]["os"]
    assert "macos-latest" in os_matrix
    assert "windows-latest" in os_matrix

    raw_text = ci_file.read_text(encoding="utf-8")
    assert "pre_release_audit.py" in raw_text
    assert "doctor.py" in raw_text
    assert "pytest" in raw_text


def test_audit_catches_secrets_personal_paths_and_agpl_imports():
    # 1. 私钥头拦截
    pem_sample = "-----BEGIN " + "RSA PRIVATE KEY-----\nMIIEowIBAAK..."
    f_pem = pre_release_audit.scan_text_for_findings("leak.txt", pem_sample)
    assert any(v["rule"] == "private_key" for v in f_pem)

    # 2. 疑似真实 API Key 拦截，且放行显式 synthetic/demo 占位符
    fake_real = "api_key = " + "sk-" + "liveAbCdEfGhIjKlMnOpQrStUvWx1234"
    f_key = pre_release_audit.scan_text_for_findings("bad.py", fake_real)
    assert any(v["rule"] == "secret_key" for v in f_key)

    safe_placeholder = "api_key = sk-synthetic-demo-99887766"
    f_safe = pre_release_audit.scan_text_for_findings("tests/sample.py", safe_placeholder)
    assert not any(v["rule"] == "secret_key" for v in f_safe)

    # 3. 个人主目录路径与外部卷路径拦截，放行通用占位路径 /Users/name/
    leak_path = "path = /Users/" + "alice_real_user99/Documents/secret"
    f_path = pre_release_audit.scan_text_for_findings("doc.md", leak_path)
    assert any(v["rule"] == "personal_path" for v in f_path)

    leak_vol = "root = /Volumes/Tool " + "Disk/private"
    f_vol = pre_release_audit.scan_text_for_findings("doc.md", leak_vol)
    assert any(v["rule"] == "personal_path" for v in f_vol)

    ok_placeholder = "示例路径：/Users/name/Documents/知识库"
    assert not any(v["rule"] == "personal_path" for v in pre_release_audit.scan_text_for_findings("doc.md", ok_placeholder))

    # 4. PyMuPDF / fitz 依赖与导入拦截
    f_dep = pre_release_audit.scan_text_for_findings("requirements.txt", "PyMuPDF>=1.23.0\n")
    assert any(v["rule"] == "forbidden_agpl_dep" for v in f_dep)

    f_imp = pre_release_audit.scan_text_for_findings("parser.py", "import fitz\n")
    assert any(v["rule"] == "forbidden_agpl_import" for v in f_imp)


def test_audit_catches_forbidden_tracked_files_and_missing_governance(tmp_path):
    (tmp_path / "config.ini").write_text("[AI_MODEL]\napi_key = test\n", encoding="utf-8")
    report = pre_release_audit.run_audit(tmp_path, tracked_files=["config.ini"])
    assert report["ok"] is False
    rules = {v["rule"] for v in report["violations"]}
    assert "forbidden_tracked_file" in rules
    assert "missing_governance_file" in rules
