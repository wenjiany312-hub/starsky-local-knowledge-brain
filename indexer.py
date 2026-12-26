"""
星空本地知识大脑 · 一键全盘文档扫描与向量化建库引擎
"""
import os
# 自动配置国内 HuggingFace 镜像源，确保无梯环境下极速自动下载向量模型
os.environ.setdefault('HF_ENDPOINT', 'https://hf-mirror.com')
import sys
import time
import json
import configparser
from pathlib import Path
import numpy as np
from vector_engine import load_embed_model

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(BASE_DIR, "config.ini")
DATA_DIR = os.path.join(BASE_DIR, "brain_data")
VECTORS_FILE = os.path.join(DATA_DIR, "vectors.npy")
DOCS_FILE = os.path.join(DATA_DIR, "documents.json")

MAX_FILE_SIZE = 50 * 1024 * 1024  # 50MB

def extract_file_content(file_path: str) -> str:
    ext = os.path.splitext(file_path)[1].lower()
    text = ""
    try:
        if ext in [".txt", ".md", ".jsonl", ".yaml", ".json", ".py"]:
            with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                text = f.read()

        elif ext == ".pdf":
            try:
                try:
                    import pymupdf
                    doc = pymupdf.open(file_path)
                except ImportError:
                    import fitz
                    doc = fitz.open(file_path)
                pages = [page.get_text() for page in doc if page.get_text()]
                text = "\n".join(pages)
                doc.close()
            except Exception:
                try:
                    import pypdf
                    reader = pypdf.PdfReader(file_path)
                    pages = [page.extract_text() for page in reader.pages if page.extract_text()]
                    text = "\n".join(pages)
                except Exception:
                    text = ""

        elif ext == ".docx":
            import docx
            doc = docx.Document(file_path)
            paras = [p.text for p in doc.paragraphs if p.text.strip()]
            text = "\n".join(paras)

        elif ext == ".xlsx":
            import openpyxl
            wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
            lines = []
            for sheet in wb.worksheets[:3]:
                for row in sheet.iter_rows(values_only=True):
                    row_vals = [str(v) for v in row if v is not None and str(v).strip()]
                    if row_vals:
                        lines.append(" | ".join(row_vals))
                    if len(lines) >= 300:
                        break
                if len(lines) >= 300:
                    break
            wb.close()
            text = "\n".join(lines)

        elif ext == ".xls":
            import xlrd
            wb = xlrd.open_workbook(file_path)
            lines = []
            for sheet in wb.sheets()[:3]:
                for r_idx in range(min(sheet.nrows, 300)):
                    row_vals = [str(sheet.cell_value(r_idx, c)).strip() for c in range(sheet.ncols)]
                    row_vals = [v for v in row_vals if v]
                    if row_vals:
                        lines.append(" | ".join(row_vals))
                    if len(lines) >= 300:
                        break
                if len(lines) >= 300:
                    break
            text = "\n".join(lines)
    except Exception:
        return ""
    return text.strip()

def chunk_text(text: str, chunk_size: int = 600, overlap: int = 100) -> list:
    if len(text) <= chunk_size:
        return [text] if len(text) >= 30 else []
    chunks = []
    start = 0
    while start < len(text):
        end = start + chunk_size
        chunk = text[start:end].strip()
        if len(chunk) >= 30:
            chunks.append(chunk)
        start += (chunk_size - overlap)
        if len(chunks) >= 50:  # 避免单一超长文档霸占索引
            break
    return chunks

def build_index(callback=None):
    """
    执行文档扫描与向量化建库核心任务
    callback(status: str, percent: int, msg: str, data: dict = None)
    """
    def emit(status, percent, msg, data=None):
        if callback:
            try:
                callback(status, percent, msg, data)
            except Exception:
                pass
        print(f"[{percent:3d}%] {msg}", flush=True)

    emit("start", 5, "正在读取配置文件 config.ini...")
    if not os.path.exists(CONFIG_FILE):
        err = "未找到配置文件 config.ini！"
        emit("error", 0, err)
        return False, err

    cfg = configparser.ConfigParser()
    cfg.read(CONFIG_FILE, encoding="utf-8-sig")

    sources = []
    if cfg.has_section("KNOWLEDGE_SOURCES"):
        for k, v in cfg.items("KNOWLEDGE_SOURCES"):
            v = v.strip()
            if v and os.path.exists(v):
                sources.append(v)

    if not sources:
        err = "还没有可用的知识目录。请先在网页左侧关联资料文件夹或拖拽上传文件，也可以在 config.ini 填写真实路径后再扫描。"
        emit("error", 0, err)
        return False, err

    emit("scanning", 10, f"发现 {len(sources)} 个有效知识库文件夹，开始全盘扫描文档...")
    chunk_size = cfg.getint("SYSTEM", "chunk_size", fallback=600)
    os.makedirs(DATA_DIR, exist_ok=True)

    valid_exts = {".pdf", ".docx", ".xlsx", ".xls", ".txt", ".md", ".jsonl", ".yaml"}
    ignore_dirs = {".git", "node_modules", "tmp", "$RECYCLE.BIN", "__pycache__", "brain_data", ".venv", "venv", ".idea", ".vscode", "models"}

    candidate_files = []
    seen = set()

    for s_path in sources:
        for root, dirs, files in os.walk(s_path):
            dirs[:] = [d for d in dirs if d not in ignore_dirs and not d.startswith(".")]
            for f in files:
                ext = os.path.splitext(f)[1].lower()
                if ext in valid_exts:
                    fp = os.path.join(root, f)
                    try:
                        sz = os.path.getsize(fp)
                        if sz > MAX_FILE_SIZE or sz < 50:
                            continue
                        if any(k in f.lower() for k in ["借款", "流水", "对账单", "发票", "社保", "密码", "合同公章"]):
                            continue
                        key = os.path.normcase(os.path.abspath(fp))
                        if key in seen:
                            continue
                        seen.add(key)
                        candidate_files.append({"path": fp, "name": f, "folder": os.path.basename(root)})
                    except Exception:
                        continue

    emit("scanning", 25, f"全盘扫描完毕！共发现 {len(candidate_files)} 份高质量实操文档，准备解析提取...", {"files_count": len(candidate_files)})
    if not candidate_files:
        err = "未发现有效文档，请检查 config.ini 中的文件夹路径配置。"
        emit("error", 25, err)
        return False, err

    all_docs = []
    all_chunks = []
    total_files = len(candidate_files)

    for idx, item in enumerate(candidate_files, 1):
        content = extract_file_content(item["path"])
        if content:
            chunks = chunk_text(content, chunk_size=chunk_size)
            for c_idx, c_text in enumerate(chunks):
                all_chunks.append(c_text)
                all_docs.append({
                    "category": item["folder"],
                    "file_name": item["name"],
                    "source": item["path"],
                    "content": c_text,
                    "chunk_index": c_idx
                })
        if idx % 15 == 0 or idx == total_files:
            p = 25 + int((idx / total_files) * 35)
            emit("extracting", p, f"文档切片提取中: [{idx}/{total_files}] 已提取 {len(all_chunks)} 条切片...", {
                "processed": idx, "total": total_files, "chunks": len(all_chunks), "current_file": item["name"]
            })

    if not all_chunks:
        err = "没有提取到有效切片内容。"
        emit("error", 60, err)
        return False, err

    emit("embedding", 65, f"切片提取完毕（共 {len(all_chunks)} 条），正在载入本地向量引擎 (BAAI/bge-small-zh-v1.5)...")
    try:
        embed_model = load_embed_model()
    except Exception as e:
        err = str(e)
        emit("error", 65, err)
        return False, err

    vectors_list = []
    batch_size = 128
    total_batches = (len(all_chunks) + batch_size - 1) // batch_size

    for b_idx, i in enumerate(range(0, len(all_chunks), batch_size), 1):
        batch = all_chunks[i:i + batch_size]
        embs = list(embed_model.embed(batch))
        vectors_list.extend(embs)
        p = 65 + int((b_idx / total_batches) * 30)
        emit("embedding", p, f"本地向量特征计算中: [{min(i + batch_size, len(all_chunks))}/{len(all_chunks)}] (批次 {b_idx}/{total_batches})...", {
            "embedded": min(i + batch_size, len(all_chunks))
        })

    emit("saving", 96, "正在持久化保存本地索引库到 brain_data/ ...")
    vectors_arr = np.array(vectors_list, dtype=np.float32)
    np.save(VECTORS_FILE, vectors_arr)
    with open(DOCS_FILE, "w", encoding="utf-8") as f:
        json.dump(all_docs, f, ensure_ascii=False)

    msg = f"本地私有知识大脑已成功构建！共收录 {len(candidate_files)} 篇文档，生成 {len(all_docs)} 条高价值实操切片。"
    emit("done", 100, msg, {
        "files": len(candidate_files), "chunks": len(all_docs), "matrix": list(vectors_arr.shape)
    })
    return True, msg

def main():
    print("=" * 65)
    print("🧠 星空本地私有知识大脑 · 一键扫描与向量化建库")
    print("=" * 65)
    success, msg = build_index()
    print("=" * 65)
    if success:
        print("🏆 " + msg)
        print("下一步: 请启动知识大脑即可畅爽提问！")
    else:
        print("❌ " + msg)
    print("=" * 65)
    input("\n按回车键退出...")

if __name__ == "__main__":
    main()
