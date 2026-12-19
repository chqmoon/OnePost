"""
Markdown → docx 转换管道（含目标体积分支决策）

职责：
  1. 解析 Markdown 中的图片引用（图床 URL / 本地 base64）
  2. 并发下载图片到临时目录，保留原始字节（无损）
  3. 把 md 中的图片 URL 重写为本地路径，pandoc 转 docx（原图嵌入）
  4. 分支决策：
     - 无损 docx ≤ 目标 → 直接交付（零画质损失）
     - 无损 docx > 目标 → 调 compressor.compress_docx() 压到目标内
  5. GIF 动画全程保留（pandoc 原样搬运，compressor 保帧）

设计取舍：
  - pandoc 图片嵌入是无损字节搬运，所以"转换+压缩"不会二次有损。
  - 判断基准用"实际生成的 docx 体积"而非"原图总和估算"，更准确。
  - 图床网络是新增依赖：下载失败会明确报错，不静默吞掉图片。

依赖：pypandoc_binary（自带 pandoc 二进制，避免镜像内 apt 安装）
"""

from __future__ import annotations

import base64
import concurrent.futures
import io
import mimetypes
import os
import re
import shutil
import subprocess
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path

import compressor

# pandoc 通过 pypandoc 调用（二进制随 pypandoc-binary 包）
try:
    import pypandoc
except ImportError:
    pypandoc = None

# 图片引用正则：匹配 ![alt](url) 与 <img src="url">，url 可带 "title"
_MD_IMG = re.compile(r"!\[([^\]]*)\]\(\s*<?([^\s)]+)>?(?:\s+\"[^\"]*\")?\s*\)")
_HTML_IMG = re.compile(r"<img\b[^>]*\bsrc\s*=\s*[\"']([^\"']+)[\"'][^>]*>", re.I)

# 下载并发与超时
MAX_WORKERS = 8
DOWNLOAD_TIMEOUT = 30
USER_AGENT = "Mozilla/5.0 (compatible; OnePost/0.2)"

ProgressCb = __import__("typing").Callable[[str, int, int], None]


def _emit(cb: ProgressCb | None, phase: str, done: int, total: int):
    if cb:
        cb(phase, done, total)


def extract_images(md_text: str) -> list[dict]:
    """提取 Markdown 中所有图片引用，返回 [{url, is_data, ext_hint}]。"""
    found = []
    seen = set()
    for m in _MD_IMG.finditer(md_text):
        url = m.group(2).strip()
        if url in seen:
            continue
        seen.add(url)
        found.append({"url": url, "raw": m.group(0)})
    for m in _HTML_IMG.finditer(md_text):
        url = m.group(1).strip()
        if url in seen:
            continue
        seen.add(url)
        found.append({"url": url, "raw": m.group(0)})
    return found


def _ext_from_url(url: str, content_type: str | None) -> str:
    """推断图片扩展名：优先 URL 路径，其次 Content-Type。"""
    path = urllib.parse.urlparse(url).path
    ext = Path(path).suffix.lower()
    if ext in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg"}:
        return ext
    if content_type:
        ct = content_type.split(";")[0].strip().lower()
        guess = {
            "image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif",
            "image/webp": ".webp", "image/bmp": ".bmp", "image/svg+xml": ".svg",
        }.get(ct)
        if guess:
            return guess
    return ".png"  # 兜底


def analyze_markdown(path: str) -> dict:
    """只读分析 Markdown：图片数量、各图 URL 与预估体积（HEAD 探测）。"""
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    imgs = extract_images(text)
    sizes = []
    for im in imgs:
        url = im["url"]
        if url.startswith("data:"):
            im["size"] = len(url)
            im["source"] = "inline"
            continue
        im["source"] = "url"
        try:
            req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=15) as r:
                im["size"] = int(r.headers.get("Content-Length", 0))
                im["content_type"] = r.headers.get("Content-Type", "")
        except Exception as e:
            im["size"] = 0
            im["error"] = str(e)[:100]
        sizes.append(im.get("size", 0))
    return {
        "md_size": os.path.getsize(path),
        "image_count": len(imgs),
        "estimated_media_bytes": sum(sizes),
        "images": [
            {"url": im["url"][:120], "size": im.get("size", 0), "source": im.get("source"),
             "error": im.get("error")}
            for im in imgs
        ],
    }


def _download_one(item: dict, idx: int, tmpdir: Path) -> tuple[int, Path | None, str | None]:
    """下载单张图片到临时目录，返回 (索引, 本地路径, 错误)。"""
    url = item["url"]
    try:
        if url.startswith("data:"):
            # data:image/png;base64,xxxx
            header, _, b64 = url.partition(",")
            ext = _ext_from_url(header, None)
            data = base64.b64decode(b64)
        else:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=DOWNLOAD_TIMEOUT) as r:
                data = r.read()
                ct = r.headers.get("Content-Type", "")
            ext = _ext_from_url(url, ct)
        # 用序号命名，避免 URL 里的非法字符与重名
        local = tmpdir / f"img_{idx:04d}{ext}"
        local.write_bytes(data)
        return idx, local, None
    except Exception as e:
        return idx, None, f"{url[:80]}: {e}"


def _rewrite_md(md_text: str, imgs: list[dict], locals_map: dict[int, Path]) -> str:
    """把 md 里的图片 URL 替换为下载后的本地绝对路径。"""
    out = md_text
    for idx, im in enumerate(imgs):
        local = locals_map.get(idx)
        if not local:
            continue  # 下载失败的图保留原 URL，pandoc 会尝试直连（尽力而为）
        escaped = str(local).replace("\\", "/")
        # 同时替换标准 md 与 html img 中的 url
        out = out.replace(im["url"], escaped)
    return out


def _pandoc_binary() -> str | None:
    """定位 pandoc 二进制：环境变量 > PATH。容器里由 pypandoc-binary 提供。"""
    env = os.getenv("PANDOC_BIN")
    if env and Path(env).exists():
        return env
    return shutil.which("pandoc")


def _pandoc_convert(md_path: Path, out_docx: Path) -> None:
    """调用 pandoc 把 md 转成 docx，原图无损嵌入。

    优先用 pypandoc 包装器；未安装时直接用系统 pandoc 二进制
    （本地开发/测试环境可能只有裸 pandoc）。两条路径行为一致。
    """
    args = ["--standalone", "--resource-path=" + str(md_path.parent)]
    if pypandoc is not None:
        pypandoc.convert_file(str(md_path), "docx", outputfile=str(out_docx), extra_args=args)
        return
    binary = _pandoc_binary()
    if not binary:
        raise RuntimeError(
            "未找到 pandoc：请安装 pypandoc-binary，或设置 PANDOC_BIN 指向 pandoc 可执行文件")
    cmd = [binary, str(md_path), "-f", "markdown", "-t", "docx", "-o", str(out_docx)] + args
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"pandoc 转换失败: {proc.stderr.strip()[:300]}")


def convert_markdown_to_docx(
    src_md: str,
    dst_docx: str,
    target_mb: float | None,
    progress: ProgressCb | None = None,
    lossless_only: bool = False,
) -> dict:
    """
    主流程：md → 下载图 → pandoc 转 docx → 分支决策（无损 / 压缩）。

    lossless_only=True 时强制无损：无论体积多大都直接交付 pandoc 原样输出，
    完全不调用压缩引擎，也不要求 target_mb（可传 None）。

    返回 dict：
      - branch: "lossless" | "compressed"
      - requested_lossless: 是否由调用方显式要求无损（区别于"恰好在目标内"）
      - source_size: md 文件大小
      - lossless_size: 无损 docx 体积
      - result_size: 最终 docx 体积
      - image_count / downloaded / failed_images
      - achieved / warning（来自 compressor）
    """
    src = Path(src_md)
    dst = Path(dst_docx)
    md_text = src.read_text(encoding="utf-8", errors="replace")
    imgs = extract_images(md_text)

    _emit(progress, "解析 Markdown", 1, 4)

    tmpdir = Path(tempfile.mkdtemp(prefix="onepost_md_"))
    locals_map: dict[int, Path] = {}
    failed: list[str] = []
    try:
        # 阶段1：并发下载图片
        with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS) as ex:
            futures = [ex.submit(_download_one, im, i, tmpdir) for i, im in enumerate(imgs)]
            done = 0
            for fut in concurrent.futures.as_completed(futures):
                idx, local, err = fut.result()
                if local:
                    locals_map[idx] = local
                else:
                    failed.append(err or f"图片 {idx} 下载失败")
                done += 1
                _emit(progress, f"下载图片 {done}/{len(imgs)}", done, max(len(imgs), 1))

        # 阶段2：重写 md 并 pandoc 转换（无损 docx）
        rewritten = _rewrite_md(md_text, imgs, locals_map)
        md_local = tmpdir / "document.md"
        md_local.write_text(rewritten, encoding="utf-8")
        _emit(progress, "转换 docx", 0, 1)
        lossless = tmpdir / "lossless.docx"
        _pandoc_convert(md_local, lossless)
        lossless_size = os.path.getsize(lossless)
        _emit(progress, "转换 docx", 1, 1)

        target_bytes = int(target_mb * 1024 * 1024) if target_mb is not None else None

        # 阶段3：分支决策
        # lossless_only=True 时完全跳过压缩，pandoc 原样输出直接交付（零画质损失）
        if lossless_only or target_bytes is None:
            shutil.copyfile(lossless, dst)
            branch = "lossless"
            extra = {}
        elif lossless_size <= target_bytes:
            # 无损分支：体积本身已在目标内，直接复制
            shutil.copyfile(lossless, dst)
            branch = "lossless"
            extra = {}
        else:
            # 压缩分支：复用现有引擎
            def comp_progress(phase, d, t):
                _emit(progress, f"压缩 · {phase}", d, t)
            extra = compressor.compress_docx(
                str(lossless), str(dst), target_mb, progress=comp_progress)
            branch = "compressed"

        return {
            "branch": branch,
            "requested_lossless": lossless_only,
            "source_size": os.path.getsize(src),
            "lossless_size": lossless_size,
            "result_size": os.path.getsize(dst),
            "image_count": len(imgs),
            "downloaded": len(locals_map),
            "failed_images": failed,
            "achieved": extra.get("achieved", True),
            "warning": extra.get("warning"),
            "steps": extra.get("steps", 0),
        }
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
