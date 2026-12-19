"""
OnePost API 服务

职责：
  - 托管 Web UI（前端静态文件）
  - 文档图片的上传 / 分析 / 压缩 / 下载
  - 任务式异步执行（压缩耗时数秒到数十秒，避免阻塞请求）
  - 预留 /api/publish 契约，供未来分发流水线调用压缩工位

启动：uvicorn app:app --host 0.0.0.0 --port 8000
"""

from __future__ import annotations

import os
import re
import shutil
import threading
import uuid
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

import compressor
import md_pipeline

BASE_DIR = Path(__file__).resolve().parent
UPLOAD_DIR = Path(os.getenv("ONPOST_UPLOAD_DIR", BASE_DIR / "uploads"))
RESULT_DIR = Path(os.getenv("ONPOST_RESULT_DIR", BASE_DIR / "results"))
FRONTEND_DIR = BASE_DIR.parent / "frontend"
for d in (UPLOAD_DIR, RESULT_DIR):
    d.mkdir(parents=True, exist_ok=True)


def stored_name(original: str, job_id: str) -> str:
    """生成与上传文件完全同名的存储文件名：<原名>.docx

    注意：完全同名意味着同名文件重复上传会互相覆盖（用户明确要求去掉短码）。
    同时清洗路径穿越与非法字符，避免恶意文件名（如 ../../etc/passwd.docx）逃出目录。
    """
    stem = Path(original or "document").stem
    stem = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", stem).strip().strip(".")
    stem = (stem or "document")[:120]
    return f"{stem}.docx"


app = FastAPI(title="OnePost API", version="0.1.0")

# 任务存储（进程内；P3 会换成持久化队列）
jobs: dict[str, dict] = {}
jobs_lock = threading.Lock()

# 目标大小预设（MB）——对应常见平台上传限制
PRESETS = {
    "bilibili": 15.0,
    "wechat": 10.0,
    "zhihu": 20.0,
    "juejin": 20.0,
    "custom": None,
}


@app.get("/api/health")
def health():
    return {"status": "ok", "version": app.version, "service": "onepost"}


@app.get("/api/presets")
def presets():
    return {"presets": PRESETS}


@app.post("/api/analyze")
async def analyze(file: UploadFile = File(...)):
    """上传 docx，返回体积与图片画像（只读，不修改）。"""
    if not file.filename or not file.filename.lower().endswith(".docx"):
        raise HTTPException(400, "仅支持 .docx 文件")
    import tempfile
    job_id = uuid.uuid4().hex
    # 分析是只读操作：文件落到系统临时目录，分析完即删，绝不污染 uploads。
    # uploads 只保留"真正压缩时上传的原件"，做到"压哪个文档，那里就是那个文档的同名文件"。
    tmp = Path(tempfile.gettempdir()) / f"onepost_analyze_{job_id}.docx"
    with tmp.open("wb") as f:
        shutil.copyfileobj(file.file, f)
    try:
        report = compressor.analyze_docx(str(tmp))
    except Exception as e:
        raise HTTPException(400, f"无法解析 docx：{e}")
    finally:
        tmp.unlink(missing_ok=True)
    return {"job_id": job_id, **report}


def _run_compress(job_id: str, src: Path, dst: Path, target_mb: float):
    def progress(phase: str, done: int, total: int):
        with jobs_lock:
            jobs[job_id]["phase"] = phase
            jobs[job_id]["progress"] = int(100 * done / total) if total else 0

    try:
        result = compressor.compress_docx(str(src), str(dst), target_mb, progress=progress)
        verify = compressor.verify_docx(str(dst))
        with jobs_lock:
            jobs[job_id].update({
                "status": "done",
                "phase": "完成",
                "progress": 100,
                "result": result,
                "verify": verify,
            })
    except Exception as e:
        with jobs_lock:
            jobs[job_id].update({"status": "error", "phase": "失败", "error": str(e)})
        # 失败时清理无效源文件；成功时保留，方便用户在 uploads 里按原文件名辨认压过哪个文档
        src.unlink(missing_ok=True)


@app.post("/api/compress")
async def compress(
    file: UploadFile = File(...),
    target_mb: float = 15.0,
    preset: str | None = None,
):
    """启动压缩任务，返回 job_id；用 /api/job/{id} 轮询进度。"""
    if not file.filename or not file.filename.lower().endswith(".docx"):
        raise HTTPException(400, "仅支持 .docx 文件")
    if preset and preset in PRESETS and PRESETS[preset]:
        target_mb = PRESETS[preset]
    if not (0.1 <= target_mb <= 500):
        raise HTTPException(400, "目标大小须在 0.1–500 MB 之间")

    job_id = uuid.uuid4().hex
    name = stored_name(file.filename, job_id)
    src = UPLOAD_DIR / name
    with src.open("wb") as f:
        shutil.copyfileobj(file.file, f)

    with jobs_lock:
        jobs[job_id] = {
            "status": "running", "phase": "排队中", "progress": 0,
            "target_mb": target_mb, "filename": file.filename,
            "result_file": name,
        }

    thread = threading.Thread(
        target=_run_compress, args=(job_id, src, RESULT_DIR / name, target_mb),
        daemon=True,
    )
    thread.start()
    return {"job_id": job_id, "status": "running"}


def _run_md_convert(job_id: str, src_md: Path, dst_docx: Path, target_mb: float | None,
                    lossless_only: bool = False):
    def progress(phase: str, done: int, total: int):
        with jobs_lock:
            jobs[job_id]["phase"] = phase
            jobs[job_id]["progress"] = int(100 * done / total) if total else 0

    try:
        result = md_pipeline.convert_markdown_to_docx(
            str(src_md), str(dst_docx), target_mb, progress=progress,
            lossless_only=lossless_only)
        verify = compressor.verify_docx(str(dst_docx))
        with jobs_lock:
            jobs[job_id].update({
                "status": "done", "phase": "完成", "progress": 100,
                "result": result, "verify": verify,
                "branch": result["branch"],
                "lossless_requested": lossless_only,
            })
    except Exception as e:
        with jobs_lock:
            jobs[job_id].update({"status": "error", "phase": "失败", "error": str(e)})
        src_md.unlink(missing_ok=True)


@app.post("/api/analyze-md")
async def analyze_md(file: UploadFile = File(...)):
    """上传 .md，只读分析：图片数量与原图预估体积。"""
    if not file.filename or not file.filename.lower().endswith((".md", ".markdown")):
        raise HTTPException(400, "仅支持 .md / .markdown 文件")
    import tempfile
    job_id = uuid.uuid4().hex
    tmp = Path(tempfile.gettempdir()) / f"onepost_analyze_{job_id}.md"
    with tmp.open("wb") as f:
        shutil.copyfileobj(file.file, f)
    try:
        report = md_pipeline.analyze_markdown(str(tmp))
    except Exception as e:
        raise HTTPException(400, f"无法解析 Markdown：{e}")
    finally:
        tmp.unlink(missing_ok=True)
    return {"job_id": job_id, **report}


@app.post("/api/convert-md")
async def convert_md(
    file: UploadFile = File(...),
    target_mb: float = 15.0,
    preset: str | None = None,
    lossless: str | None = None,
):
    """上传 .md → 转 docx。

    lossless=true 时强制无损：不设目标体积、不调用压缩引擎，原图直接嵌入。
    lossless=false 时按 target_mb 做分支决策（体积已在目标内则无损交付，否则压到目标内）。
    返回 job_id，轮询 /api/job/{id}。

    注意：lossless 用 str 接收再手动解析 —— FastAPI 对 multipart 表单里的 bool
    类型参数在部分版本解析不稳定（实测 "true" 被当成 False），字符串判定更可靠。
    """
    if not file.filename or not file.filename.lower().endswith((".md", ".markdown")):
        raise HTTPException(400, "仅支持 .md / .markdown 文件")

    lossless_bool = str(lossless).strip().lower() in {"true", "1", "yes", "on"}
    effective_target: float | None = None
    if not lossless_bool:
        if preset and preset in PRESETS and PRESETS[preset]:
            target_mb = PRESETS[preset]
        if not (0.1 <= target_mb <= 500):
            raise HTTPException(400, "目标大小须在 0.1–500 MB 之间")
        effective_target = target_mb

    job_id = uuid.uuid4().hex
    stem = Path(file.filename).stem
    stem = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", stem).strip().strip(".")[:120] or "document"
    name = f"{stem}.docx"
    src = UPLOAD_DIR / f"{stem}.md"
    with src.open("wb") as f:
        shutil.copyfileobj(file.file, f)

    with jobs_lock:
        jobs[job_id] = {
            "status": "running", "phase": "排队中", "progress": 0,
            "target_mb": effective_target, "filename": file.filename,
            "result_file": name, "source_type": "markdown",
            "lossless_requested": lossless_bool,
        }

    thread = threading.Thread(
        target=_run_md_convert,
        args=(job_id, src, RESULT_DIR / name, effective_target, lossless_bool),
        daemon=True,
    )
    thread.start()
    return {"job_id": job_id, "status": "running"}


@app.get("/api/job/{job_id}")
def get_job(job_id: str):
    with jobs_lock:
        job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, "任务不存在")
    return job


@app.get("/api/download/{job_id}")
def download(job_id: str):
    with jobs_lock:
        job = jobs.get(job_id)
    if not job or job["status"] != "done":
        raise HTTPException(404, "任务未完成或不存在")
    path = RESULT_DIR / job["result_file"]
    if not path.exists():
        raise HTTPException(404, "结果文件已丢失")
    original = job.get("filename", "output.docx")
    stem = Path(original).stem
    branch = job.get("branch")
    if branch == "lossless":
        filename = f"{stem}.docx"  # 无损转换，保持原名
    else:
        filename = f"{stem}_compressed.docx"
    return FileResponse(
        path,
        filename=filename,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )


# ---- 未来分发流水线的契约占位（P1 实现）----
@app.post("/api/publish")
def publish_placeholder():
    return JSONResponse(
        status_code=501,
        content={"detail": "发布接口将在 P1（B站专栏适配器）实现"},
    )


# 前端静态资源（放在最后，避免覆盖 API 路由）
if (FRONTEND_DIR / "index.html").exists():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
