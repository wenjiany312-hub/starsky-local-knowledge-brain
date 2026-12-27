"""星空本地知识大脑 v0.7.0「曜石星穹」旗舰 UI 重构回归与契约测试。"""
from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

import mcp_server
import updater
from scripts import pre_release_audit

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_v070_version_consistency_across_repo():
    assert updater.APP_VERSION == "0.7.1"
    assert mcp_server.SERVER_VERSION == "0.7.1"
    pyproject_text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'version = "0.7.1"' in pyproject_text
    changelog_text = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "## [v0.7.1]" in changelog_text


def test_v070_obsidian_dual_theme_tokens_and_architecture():
    html_text = (REPO_ROOT / "index.html").read_text(encoding="utf-8")

    # 方案 A「曜石星穹」双态核心色板（星穹暗夜 + 暖曜昼白）
    for token in ("#090A0F", "#10131C", "#171B26", "#ECEAE4", "#FCFBF8", "#F4F2EC"):
        assert token in html_text, f"Missing Scheme A token {token} in index.html"

    # 悬浮岛高光描边、等宽数字排版与无障碍减动效
    assert "tabular-nums" in html_text
    assert "prefers-reduced-motion" in html_text
    assert "--bg-shell" in html_text
    assert "--specular-rim" in html_text

    # 聚光灯指挥舱与真实数据驱动 3 卡 Bento 脉冲结构
    assert 'id="bentoPulseGrid"' in html_text
    assert 'id="bentoStatFiles"' in html_text
    assert 'id="bentoStatChunks"' in html_text
    assert 'id="bentoRecentList"' in html_text
    assert 'id="bentoLatestNote"' in html_text

    # 严禁硬编码演示假数字到生产 index.html
    assert "135,101" not in html_text
    assert "1,539,737" not in html_text

    # macOS 双栏系统设置中心结构
    assert "settings-split" in html_text
    assert 'id="settingsTabModels"' in html_text
    assert 'id="settingsTabMcp"' in html_text
    assert 'id="settingsTabSystem"' in html_text
    assert 'id="settingsTabHelp"' in html_text
    assert 'id="settingsTabUpdate"' in html_text

    # 既有关键功能 ID 零回归
    for req_id in (
        "btnToggleSidebar",
        "btnToggleDrawer",
        "btnToggleTheme",
        "btnFocusMode",
        "btnTogglePageWidth",
        "btnModelPill",
        "topbarModelLamp",
        "topbarEffortGroup",
        "btnImportMenu",
        "importPopoverMenu",
        "windowDropOverlay",
        "localSearchInput",
        "floatingBatchBar",
        "noteQuickInput",
        "readerMarkdownEditor",
        "readerChatDock",
        "backupPanel",
        "serviceNotice",
        "taskTabs",
    ):
        assert f'id="{req_id}"' in html_text, f"Missing required DOM ID: {req_id}"

    # 严禁回归已删除的笨重拖拽盒与 transition: all
    assert 'id="uploadDropzone"' not in html_text
    assert "transition: all" not in html_text and "transition:all" not in html_text


def test_v070_index_inline_js_syntax_and_clean_audit():
    html_text = (REPO_ROOT / "index.html").read_text(encoding="utf-8")
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html_text, flags=re.S | re.I)
    assert scripts, "index.html must contain inline script"

    node = shutil.which("node")
    if node:
        for idx, code in enumerate(scripts):
            with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as tf:
                tf.write(code)
                tf_path = Path(tf.name)
            try:
                proc = subprocess.run([node, "--check", str(tf_path)], capture_output=True, text=True)
                assert proc.returncode == 0, f"Inline script #{idx} JS syntax error: {proc.stderr}"
            finally:
                tf_path.unlink(missing_ok=True)

    audit = pre_release_audit.run_audit(REPO_ROOT)
    assert audit["ok"] is True, f"pre_release_audit violations: {audit['violations']}"
