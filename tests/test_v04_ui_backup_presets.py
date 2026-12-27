"""星空本地知识大脑 v0.4.0 专项自动化测试 (tests/test_v04_ui_backup_presets.py)。

覆盖验证：
1. 国产云端预设官方地址全量校验（含 DeepSeek / 百炼 / Kimi / 智谱 / MiniMax 新域名 / 小米 MiMo + Token Plan 提示 / 硅基流动 / 自定义国产接口）；
2. 安全本地备份：sqlite3 在线备份、默认排除 config.ini（零 API Key 泄露）、manifest.json 元数据统计、显式 include_config=True 警告；
3. Zip-Slip 路径穿越 / 绝对路径 / 符号链接 / 非白名单文件 / 缺 manifest 严格阻断；
4. 回滚保护恢复：恢复前自动保存 pre_restore_rollback_<timestamp>.zip、原子恢复 DB/便签/对话并热重载检索引擎，默认不覆盖 config.ini；
5. 人工编辑后 AI 报告导出（MD / HTML / CSV / XLSX）均使用编辑后正文并完整保留全部源文件与页码出处；
6. 新版 Notion 暖纸 UI、宽屏模式、可折叠引用出处、内置帮助与诚实边界声明、Markdown 冒号加粗边界、v0.4.0 版本与发布前安全审计 0 违规。
"""
from __future__ import annotations

import io
import json
import shutil
import sqlite3
import subprocess
import sys
import zipfile
from pathlib import Path

import openpyxl
import pytest
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import app_paths
import backup_restore
import config_io
import exporter
import indexer
import model_adapter
import notes_store
import updater
import web_app
from scripts import pre_release_audit


@pytest.fixture()
def isolated_v04_env(tmp_path, monkeypatch):
    data_dir = tmp_path / "v04_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STARSKY_DATA_DIR", str(data_dir))
    monkeypatch.setenv("STARSKY_HOME", str(REPO_ROOT))

    web_app._CATALOG_CACHE["key"] = None
    web_app._CATALOG_CACHE["data"] = None
    web_app._SYS_SOURCE_CACHE["key"] = None
    web_app._SYS_SOURCE_CACHE["counts"] = {}
    web_app.engine._stats_cache = None
    web_app.engine.documents = []
    web_app.engine.vectors = None
    web_app.engine._last_loaded_dir = ""

    app_paths.ensure_config_exists()
    yield data_dir


# ==============================================================================
# 1. 国产模型预设官方地址校验（含 MiniMax 与小米 MiMo）
# ==============================================================================


def test_domestic_cloud_cn_presets_official_urls_and_xiaomi_mimo(isolated_v04_env):
    expected = {
        "deepseek": ("https://api.deepseek.com/v1", "deepseek-chat"),
        "dashscope": ("https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-plus"),
        "moonshot": ("https://api.moonshot.cn/v1", "moonshot-v1-8k"),
        "zhipu": ("https://open.bigmodel.cn/api/paas/v4", "glm-4-flash"),
        "minimax": ("https://api.minimaxi.com/v1", "MiniMax-M4"),
        "xiaomi_mimo": ("https://api.xiaomimimo.com/v1", "mimo-v2.6-flash"),
        "siliconflow": ("https://api.siliconflow.cn/v1", "Qwen/Qwen2.5-7B-Instruct"),
    }

    cn_presets = {p["id"]: p for p in model_adapter.MODEL_PRESETS if p["mode"] == "cloud_cn"}
    for pid, (url, default_model) in expected.items():
        assert pid in cn_presets, f"缺少国产预设: {pid}"
        assert cn_presets[pid]["api_base"] == url
        assert cn_presets[pid]["default_model"] == default_model
        assert cn_presets[pid]["requires_key"] is True
        assert cn_presets[pid].get("is_custom") is False

    # 小米 MiMo 附带 Token Plan 地址提示
    mimo = cn_presets["xiaomi_mimo"]
    assert "token-plan-cn.xiaomimimo.com/v1" in mimo.get("note", "")
    assert mimo.get("token_plan_url") == "https://token-plan-cn.xiaomimimo.com/v1"

    # 自定义国产接口标记为 is_custom=True
    assert "custom_cn" in cn_presets
    assert cn_presets["custom_cn"]["is_custom"] is True

    # URL 自动推导正确识别小米 MiMo 与 MiniMax 新域名
    assert model_adapter._infer_mode_and_provider("https://api.xiaomimimo.com/v1") == ("cloud_cn", "xiaomi_mimo")
    assert model_adapter._infer_mode_and_provider("https://api.minimaxi.com/v1") == ("cloud_cn", "minimax")

    # /api/config/model 正确返回全部预设
    client = TestClient(web_app.app)
    cfg = client.get("/api/config/model").json()
    preset_ids = {p["id"] for p in cfg["presets"]}
    assert set(expected.keys()).issubset(preset_ids)
    assert "custom_cn" in preset_ids


# ==============================================================================
# 2. 原子备份默认排除 config.ini（零密钥泄露）与显式 include_config 警告
# ==============================================================================


def test_backup_excludes_config_by_default_and_never_leaks_api_key(isolated_v04_env, tmp_path):
    secret_key = "sk-synthetic-backup-guard-secret-99887766"
    model_adapter.save_model_settings(
        {
            "mode": "cloud_cn",
            "provider": "deepseek",
            "api_base": "https://api.deepseek.com/v1",
            "api_key": secret_key,
            "model_name": "deepseek-chat",
        },
        cfg_path=app_paths.get_config_file(),
    )

    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "doc_alpha.md").write_text("# 备份验证文档\n核心锚点：BACKUP_ALPHA_2026。", encoding="utf-8")
    config_io.upsert_source(app_paths.get_config_file(), str(kb))
    ok, _ = indexer.build_index(enable_vector=False)
    assert ok
    notes_store.create_note({"title": "关键便签", "content": "备份时必须保留这条便签", "category": "测试"})

    client = TestClient(web_app.app)
    r_def = client.post("/api/backup/create", json={})
    assert r_def.status_code == 200
    b_def = r_def.json()
    assert b_def["ok"] is True
    assert b_def["includes_config"] is False
    assert b_def["manifest"]["app_version"] == updater.APP_VERSION
    assert b_def["manifest"]["counts"]["indexed_files"] == 1
    assert b_def["manifest"]["counts"]["notes"] == 1

    # 检查默认 ZIP 内部：绝不含 config.ini，且任意文件内容均不含明文 API Key
    zip_path = Path(b_def["path"])
    assert zip_path.is_file()
    with zipfile.ZipFile(zip_path, "r") as zf:
        names = set(zf.namelist())
        assert "manifest.json" in names
        assert "brain_data/index.sqlite" in names
        assert "brain_data/workspace.db" in names
        assert "config.ini" not in names
        for member in names:
            raw_bytes = zf.read(member)
            assert secret_key.encode("utf-8") not in raw_bytes, f"API Key 泄露于 {member}"

    # 显式 include_config=True 时包含 config.ini 并给出明确警告
    r_inc = client.post("/api/backup/create", json={"include_config": True})
    assert r_inc.status_code == 200
    b_inc = r_inc.json()
    assert b_inc["includes_config"] is True
    assert "config.ini" in b_inc["warning"]
    with zipfile.ZipFile(b_inc["path"], "r") as zf:
        assert "config.ini" in zf.namelist()


# ==============================================================================
# 3. Zip-Slip、符号链接与非法归档拦截
# ==============================================================================


def test_backup_zip_slip_and_malicious_archive_blocked(isolated_v04_env, tmp_path):
    bdir = backup_restore.get_backups_dir(isolated_v04_env, create=True)
    valid_manifest = json.dumps({"format_version": 1, "app_version": "0.4.0"}).encode("utf-8")

    malicious_cases = [
        ("zipslip_parent.zip", "../escape.txt", b"evil"),
        ("zipslip_nested.zip", "brain_data/../../escape.txt", b"evil"),
        ("zipslip_abs.zip", "/etc/passwd", b"evil"),
        ("zipslip_win.zip", r"brain_data\index.sqlite", b"evil"),
        ("zipslip_drive.zip", "C:evil.txt", b"evil"),
        ("unauthorized_file.zip", "evil_script.py", b"print(1)"),
    ]
    for zname, bad_member, data in malicious_cases:
        zp = bdir / zname
        with zipfile.ZipFile(zp, "w") as zf:
            zf.writestr("manifest.json", valid_manifest)
            # Preserve the raw ZIP member even on Windows, where ZipInfo converts separators.
            entry = zipfile.ZipInfo(bad_member)
            entry.filename = bad_member
            zf.writestr(entry, data)
        with zipfile.ZipFile(zp) as zf:
            assert zf.infolist()[-1].orig_filename == bad_member
        with pytest.raises(backup_restore.BackupValidationError):
            backup_restore.validate_backup_zip(zp)
        with pytest.raises(backup_restore.BackupValidationError):
            backup_restore.restore_backup(zname, data_dir=isolated_v04_env)

    # 符号链接拦截
    sym_zip = bdir / "symlink_attack.zip"
    with zipfile.ZipFile(sym_zip, "w") as zf:
        zf.writestr("manifest.json", valid_manifest)
        zi = zipfile.ZipInfo("chat_history.json")
        zi.external_attr = (0o120777 << 16)
        zf.writestr(zi, "/etc/passwd")
    with pytest.raises(backup_restore.BackupValidationError):
        backup_restore.validate_backup_zip(sym_zip)

    # 缺少 manifest.json 拦截
    no_manifest = bdir / "no_manifest.zip"
    with zipfile.ZipFile(no_manifest, "w") as zf:
        zf.writestr("chat_history.json", "[]")
    with pytest.raises(backup_restore.BackupValidationError):
        backup_restore.validate_backup_zip(no_manifest)

    # Web API 拦截路径穿越文件名
    client = TestClient(web_app.app)
    r_trav = client.post("/api/backup/restore", json={"filename": "../outside.zip"})
    assert r_trav.status_code == 400
    assert r_trav.json()["ok"] is False


# ==============================================================================
# 4. 回滚保护恢复 + 实时引擎重载 + config.ini 保护
# ==============================================================================


def test_restore_creates_rollback_snapshot_and_reloads_engine(isolated_v04_env, tmp_path):
    kb = tmp_path / "kb"
    kb.mkdir()
    doc_a = kb / "before_doc.md"
    doc_a.write_text("# 初始文档\n唯一锚点：RESTORE_BEFORE_TOKEN_101。", encoding="utf-8")
    config_io.upsert_source(app_paths.get_config_file(), str(kb))
    ok, _ = indexer.build_index(enable_vector=False)
    assert ok

    note_before = notes_store.create_note({"title": "恢复前原始便签", "content": "原始状态便签内容"})
    client = TestClient(web_app.app)
    client.post("/api/history", json=[{"query": "初始提问", "answer": "初始回答"}])

    # 1. 创建备份快照
    r_create = client.post("/api/backup/create", json={"note": "v1 基线"})
    assert r_create.status_code == 200
    backup_filename = r_create.json()["filename"]

    # 2. 修改当前数据与配置（模拟误操作后需要恢复）
    model_adapter.save_model_settings(
        {
            "mode": "cloud_cn",
            "provider": "xiaomi_mimo",
            "api_base": "https://api.xiaomimimo.com/v1",
            "api_key": "sk-synthetic-live-config-preserve-0001",
            "model_name": "mimo-v2.6-flash",
        },
        cfg_path=app_paths.get_config_file(),
    )
    notes_store.delete_note(note_before["id"])
    notes_store.create_note({"title": "误操作后的新便签", "content": "即将被回滚保护保存"})
    doc_a.unlink()
    (kb / "after_doc.md").write_text("# 变更后文档\n唯一锚点：MUTATED_AFTER_TOKEN_202。", encoding="utf-8")
    ok2, _ = indexer.build_index(enable_vector=False)
    assert ok2
    old = client.get("/api/chats").json()
    updated = client.post("/api/chats", json={"revision": old["revision"], "op": "save",
        "id": old["active"], "turns": old["turns"] + [{"query": "变更后提问", "answer": "变更后回答"}]})
    assert len(updated.json()["turns"]) == 2

    # 确认变更后状态生效
    assert len(client.post("/api/search", json={"query": "MUTATED_AFTER_TOKEN_202"}).json()["results"]) == 1
    assert len(client.post("/api/search", json={"query": "RESTORE_BEFORE_TOKEN_101"}).json()["results"]) == 0

    # 3. 执行恢复 -> 自动生成 pre_restore_rollback_<timestamp>.zip 并重载引擎
    r_rest = client.post("/api/backup/restore", json={"filename": backup_filename, "restore_config": False})
    assert r_rest.status_code == 200, r_rest.text
    rest_data = r_rest.json()
    assert rest_data["ok"] is True
    rb = rest_data["rollback_backup"]
    assert rb["filename"].startswith("pre_restore_rollback_")
    assert Path(rb["path"]).is_file()

    # 4. 验证实时引擎、便签与对话历史全部恢复到基线状态
    r_s1 = client.post("/api/search", json={"query": "RESTORE_BEFORE_TOKEN_101"}).json()
    assert len(r_s1["results"]) == 1
    r_s2 = client.post("/api/search", json={"query": "MUTATED_AFTER_TOKEN_202"}).json()
    assert len(r_s2["results"]) == 0

    notes_after = notes_store.list_notes()
    assert any(n["title"] == "恢复前原始便签" for n in notes_after)
    assert not any(n["title"] == "误操作后的新便签" for n in notes_after)

    hist_after = client.get("/api/history").json()
    assert len(hist_after) == 1 and hist_after[0]["answer"] == "初始回答"

    # 5. 默认 restore_config=False 不覆盖当前 config.ini
    cur_cfg = model_adapter.load_model_settings(config_io.load_config(app_paths.get_config_file()))
    assert cur_cfg["provider"] == "xiaomi_mimo"
    assert cur_cfg["model_name"] == "mimo-v2.6-flash"

    # 6. /api/backup/list 同时可见原备份与回滚快照
    r_list = client.get("/api/backup/list").json()
    fnames = [b["filename"] for b in r_list["backups"]]
    assert backup_filename in fnames
    assert rb["filename"] in fnames


# ==============================================================================
# 5. 人工编辑后 AI 报告导出（MD / HTML / CSV / XLSX）完整保留出处与页码
# ==============================================================================


def test_edited_report_export_uses_human_text_and_preserves_citations(isolated_v04_env):
    edited_md = "## 人工核对后的最终结论\n\n广告前贡献：**12 元 / 单** [1]，退货率控制目标修正为 **1.8%** [2]。"
    payload = {
        "kind": "qa",
        "title": "广告利润核对报告",
        "query": "如何核算广告前贡献与退货率？",
        "answer": edited_md,
        "edited": True,
        "citations": [
            {
                "file_name": "利润测算模型.pdf",
                "category": "财务与数据",
                "location": "第 4 页",
                "score": 0.96,
                "source": "/mock/finance/利润测算模型.pdf",
                "content": "扣除商品、履约、平台等可变成本后的广告前贡献为 12 元/单。",
            },
            {
                "file_name": "品质复盘表.xlsx",
                "category": "供应链",
                "location": "Sheet: Q4汇总",
                "score": 0.91,
                "source": "/mock/ops/品质复盘表.xlsx",
                "content": "季度退货率控制在 1.8%-2.1% 区间。",
            },
        ],
    }

    # MD
    _, md_bytes = exporter.export_markdown(payload)
    md_text = md_bytes.decode("utf-8")
    assert "已人工核对编辑" in md_text
    assert "人工核对后的最终结论" in md_text
    assert "利润测算模型.pdf" in md_text and "第 4 页" in md_text
    assert "品质复盘表.xlsx" in md_text and "Sheet: Q4汇总" in md_text

    # HTML
    _, html_bytes = exporter.export_html(payload)
    html_text = html_bytes.decode("utf-8")
    assert "已人工核对编辑" in html_text
    assert "人工核对后的最终结论" in html_text
    assert "利润测算模型.pdf" in html_text and "第 4 页" in html_text
    assert "Sheet: Q4汇总" in html_text

    # CSV（保留全部引用行 + 人工编辑正文）
    _, csv_bytes = exporter.export_csv(payload)
    csv_text = csv_bytes.decode("utf-8-sig")
    assert "利润测算模型.pdf" in csv_text and "第 4 页" in csv_text
    assert "品质复盘表.xlsx" in csv_text and "Sheet: Q4汇总" in csv_text
    assert "人工核对后的最终结论" in csv_text

    # XLSX（Sheet 1 引用明细 + Sheet 2 人工编辑正文）
    _, xlsx_bytes = exporter.export_xlsx(payload)
    wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes))
    assert "导出结果" in wb.sheetnames
    assert "AI整理正文" in wb.sheetnames
    ws1 = wb["导出结果"]
    assert ws1.cell(2, 2).value == "利润测算模型.pdf"
    assert ws1.cell(2, 4).value == "第 4 页"
    assert ws1.cell(3, 2).value == "品质复盘表.xlsx"
    assert ws1.cell(3, 4).value == "Sheet: Q4汇总"
    ws2 = wb["AI整理正文"]
    sheet2_text = "\n".join(str(row[1] or "") for row in ws2.iter_rows(values_only=True))
    assert "人工核对后的最终结论" in sheet2_text
    assert "已人工核对编辑" in sheet2_text
    wb.close()


# ==============================================================================
# 5b. 出版级离线 HTML 渲染器 + 3 套主题 + H1 标题提取 + XSS 防护 + 商业报告美化预设
# ==============================================================================


def test_publication_grade_html_export_three_themes_markdown_and_xss(isolated_v04_env):
    realistic_md = (
        "# 亚马逊 AMC 实操步骤深度版：从人群创建到实验验收\n\n"
        "> **核心结论：**先用 14 天加购未购人群做小预算对照实验 [1]，单均成本控制在 **9 美元** 以内。\n\n"
        "## 一、核心指标对比表\n\n"
        "| 阶段 | 建议预算 | 验收阈值 |\n"
        "| :--- | :---: | ---: |\n"
        "| 冷启动对照 | $30/天 | CTR >= 0.85% [1] |\n"
        "| 放量扩展 | $120/天 | ACOS <= 18% [2] |\n\n"
        "> **💡 AI 延伸补充：**建议同步监控自然位与品牌新客占比变化。\n\n"
        "## 二、落地检查清单\n\n"
        "- [x] 核对商品与履约可变成本（广告前贡献：**12 元 / 单**）\n"
        "- [ ] 配置 AMC 人群 SQL 并启动 14 天对照 <script>alert(1)</script>\n\n"
        "```sql\nSELECT user_id FROM amc_cart_abandoners LIMIT 100;\n```\n"
    )
    payload = {
        "kind": "qa",
        "title": "请把上面方案继续扩写实操步骤",
        "query": "请把上面方案继续扩写实操步骤",
        "answer": realistic_md,
        "model_name": "deepseek-chat",
        "boundary_label": "国内云端",
        "edited": True,
        "citations": [
            {
                "file_name": "AMC实操手册.pdf",
                "category": "广告与投放",
                "location": "第 6 页",
                "score": 0.96,
                "source": "/mock/ads/AMC实操手册.pdf",
                "content": "加购未购 14 天人群对照实验操作指南。",
            },
            {
                "file_name": "预算阈值表.xlsx",
                "category": "财务与数据",
                "location": "Sheet: 广告预算",
                "score": 0.90,
                "source": "/mock/fin/预算阈值表.xlsx",
                "content": "放量阶段目标 ACOS 控制在 18% 以内。",
            },
        ],
    }

    client = TestClient(web_app.app)
    for theme_id in ("business_tabler", "notion_paper", "print_clean"):
        resp = client.post("/api/export/html", json={**payload, "theme": theme_id})
        assert resp.status_code == 200
        html_text = resp.content.decode("utf-8")

        # 主题标记与真实 H1 标题提取（不再把追问指令当主标题）
        assert f'data-export-theme="{theme_id}"' in html_text
        assert "<title>亚马逊 AMC 实操步骤深度版：从人群创建到实验验收</title>" in html_text
        assert "<h1>亚马逊 AMC 实操步骤深度版：从人群创建到实验验收</h1>" in html_text

        # 完整渲染结构标签 + 章节目录 + 跳转引用脚标 + 底部来源表
        assert '<aside class="toc-sidebar"' in html_text
        assert '<table class="md-table">' in html_text
        assert "<blockquote class=\"callout" in html_text
        assert '<ul class="task-list">' in html_text
        assert '<pre class="code-block">' in html_text
        assert "<strong>9 美元</strong>" in html_text
        assert "<strong>12 元 / 单</strong>" in html_text
        assert "<strong>💡 AI 延伸补充：</strong>" in html_text
        assert 'href="#cite-1"' in html_text
        assert 'id="cite-1"' in html_text
        assert "AMC实操手册.pdf" in html_text and "第 6 页" in html_text
        assert "Sheet: 广告预算" in html_text
        assert "@media print" in html_text

        # 零原始 Markdown 语法泄露
        assert "| :--- |" not in html_text
        assert "## 一、核心指标对比表" not in html_text
        assert "- [ ] 配置 AMC" not in html_text
        assert "```sql" not in html_text

        # 严格 XSS 防护
        assert "<script>alert(1)</script>" not in html_text
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_text

    # 内置商业报告排版美化预设存在
    assert "report_beautify" in model_adapter.PROMPT_PRESETS
    assert "商业报告" in model_adapter.PROMPT_PRESETS["report_beautify"]["name"]


# ==============================================================================
# 6. Markdown 中文冒号+数字加粗边界测试 (sanitizer.js)
# ==============================================================================


def test_sanitizer_chinese_colon_bold_edge_cases():
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node not installed")

    js_check = r"""
const S = require("./sanitizer.js");
const cases = [
  {
    name: "colon_before_digits_bold",
    input: "扣除商品、履约、平台等可变成本后的广告前贡献：**12 元 / 单**",
    mustContain: "<strong>12 元 / 单</strong>",
    mustNotContain: "**12"
  },
  {
    name: "colon_before_unclosed_eol_bold",
    input: "扣除商品、履约、平台等可变成本后的广告前贡献：**12 元 / 单",
    mustContain: "<strong>12 元 / 单</strong>",
    mustNotContain: "**12"
  },
  {
    name: "bold_label_colon_followed_by_cjk",
    input: "**核心结论：**先用小预算跑精准匹配",
    mustContain: "<strong>核心结论：</strong>先用",
    mustNotContain: "**"
  },
  {
    name: "inline_code_preserved",
    input: "保持代码 `**12 元**` 不被改写，而正文：**12 元 / 单**",
    mustContain: "`**12 元**`",
    mustNotContain: "正文：**12"
  }
];
for (const c of cases) {
  const out = S.preprocessChineseMarkdown(c.input);
  if (!out.includes(c.mustContain) || out.includes(c.mustNotContain)) {
    console.error("FAIL", c.name, "=>", out);
    process.exit(1);
  }
}
console.log("ALL_OK");
"""
    proc = subprocess.run([node_bin, "-e", js_check], cwd=str(REPO_ROOT), capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "ALL_OK" in proc.stdout


# ==============================================================================
# 7. UI 护栏、帮助内容诚实边界、v0.4.0 版本与发布前安全审计 0 违规
# ==============================================================================


def test_ui_help_notion_guardrails_version_and_audit():
    html_text = (REPO_ROOT / "index.html").read_text(encoding="utf-8")

    # v0.7.0 曜石星穹双态（星穹暗夜 + 暖曜昼白）核心色板
    assert "#090A0F" in html_text
    assert "#10131C" in html_text
    assert "#171B26" in html_text
    assert "#ECEAE4" in html_text
    assert "#FCFBF8" in html_text
    assert "#F4F2EC" in html_text

    # 移除笨重虚线拖拽上传盒，改为紧凑导入菜单与全窗拖拽层
    assert 'id="uploadDropzone"' not in html_text
    assert 'id="btnImportMenu"' in html_text
    assert 'id="importPopoverMenu"' in html_text
    assert 'id="windowDropOverlay"' in html_text

    # 默认折叠便签快记条、宽屏切换、可折叠引用出处、全屏沟通与编辑
    assert 'id="noteQuickInput"' in html_text
    assert 'id="btnTogglePageWidth"' in html_text
    assert "cite-disclosure-bar" in html_text
    assert "全屏沟通与编辑" in html_text
    assert 'id="readerMarkdownEditor"' in html_text
    assert 'id="readerChatDock"' in html_text

    # 顶栏 ? 帮助弹窗 + 设置中心「使用说明」Tab + 诚实能力边界（OCR / 速度依赖硬件）
    assert 'id="btnOpenHelp"' in html_text
    assert 'id="helpModal"' in html_text
    assert 'id="settingsTabHelp"' in html_text
    assert "暂未内置扫描版" in html_text and "OCR" in html_text
    assert "不做所有设备一律毫秒级" in html_text
    assert "已自动填入官方接口地址，直接粘贴 API Key 即可" in html_text
    assert "云端数据边界与计费说明" in html_text
    assert 'id="backupPanel"' in html_text

    # 版本号 0.7.0 同步 + 审计 0 违规
    assert updater.APP_VERSION == "0.7.0"
    assert 'version = "0.7.0"' in (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "[v0.7.0]" in (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")

    audit = pre_release_audit.run_audit(REPO_ROOT)
    assert audit["ok"] is True, f"Audit violations: {audit['violations']}"
    assert audit["violations_count"] == 0
