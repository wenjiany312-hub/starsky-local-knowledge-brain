# 贡献指南 (CONTRIBUTING)

欢迎参与 **星空本地知识大脑 (Starsky Local Knowledge Brain)** 的改进与共建。提交 Issue 或 Pull Request 前，请确认遵循以下开源规范与安全基线。

## 一、开发环境搭建

本项目要求 Python `>=3.11,<3.14`，推荐使用 `uv` 管理可复现的隔离环境：

```bash
uv sync --frozen --extra dev --python 3.12
.venv/bin/python doctor.py
.venv/bin/pytest -v
```

## 二、提交前必检红线

1. **零密钥与隐私零泄露**：严禁提交真实 `config.ini`、`.env`、个人本地绝对路径或任何真实 API Key。
2. **依赖许可合规**：严禁引入 GPL / AGPL 强传染性依赖（如 `PyMuPDF` / `fitz`）。新增任何第三方依赖后，必须同步更新 `pyproject.toml`、`uv.lock`、`requirements.txt` 与 `THIRD_PARTY_LICENSES.md`。
3. **测试隔离**：所有测试必须使用 `tests/fixtures/` 中的合成脱敏文档，并通过 `STARSKY_DATA_DIR` 或 pytest `tmp_path` 完全隔离，绝不读写开发者真实的桌面、应用程序目录或个人文档目录。
4. **发布前审计通过**：提交 PR 前请运行以下两条命令并确认全部通过：
   ```bash
   .venv/bin/python scripts/pre_release_audit.py
   .venv/bin/pytest -v
   ```

## 三、分支与提交风格

- 推荐使用 Conventional Commits 前缀：`feat:` / `fix:` / `docs:` / `test:` / `chore:` / `refactor:`。
- 涉及跨平台启动器、安装脚本或路径逻辑的改动，请在 PR 描述中明确标注哪些平台已真机实测、哪些平台仅完成静态/CI 检查。
