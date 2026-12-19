"""
OnePost 图片管线 / docx 压缩核心引擎

设计目标：在给定目标大小下，最大化图片画质。
策略：逐图边际贪心 —— 每次挑「每损失一份画质能省下最多字节」的那张图降一级，
直到总体积达标。每张图的每一级编码按需生成并缓存，不做无谓的全量试压。

关键保证：
  1. 不改一个字的正文 —— 只在 zip 层替换 word/media/ 图片二进制；
  2. 同步改写文件名 / document.xml.rels / [Content_Types].xml，Word 可正常打开；
  3. GIF 保留动画；透明图保留 alpha；防增大（压完更大就保留原图）。
"""

from __future__ import annotations

import io
import os
import zipfile
from dataclasses import dataclass, field
from typing import Callable, Optional

from PIL import Image, ImageSequence

MEDIA_PREFIX = "word/media/"
RELS_PART = "word/_rels/document.xml.rels"
CT_PART = "[Content_Types].xml"

# 安全余量：目标大小里留 2% 给 zip 容器开销与误差
SAFETY_RATIO = 0.98

# 画质阶梯：从高到低。cost 表示「降这一级的视觉代价」，用于贪心比较。
# Photo：先降 JPEG quality，触底后再降分辨率。
PHOTO_QUALITIES = [95, 90, 85, 82, 78, 74, 70, 66, 62, 58, 54, 50]
PHOTO_SCALES = [0.92, 0.85, 0.78, 0.70, 0.62, 0.55, 0.48]
# Graphic（少色/线稿/文字图）：PNG 调色板，先减色再降分辨率
GRAPHIC_COLORS = [256, 192, 128, 96, 64, 48, 32]
# Alpha（透明图）：PNG 减色（保留 alpha）
ALPHA_COLORS = [256, 192, 128, 96, 64, 48, 32]

ProgressCb = Optional[Callable[[str, int, int], None]]  # (phase, done, total)


@dataclass
class ImageInfo:
    name: str
    kind: str            # photo / graphic / alpha / animated
    width: int
    height: int
    source_size: int
    frames: int = 1
    source_bytes: bytes = field(repr=False, default=b"")

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "kind": self.kind,
            "width": self.width,
            "height": self.height,
            "frames": self.frames,
            "source_size": self.source_size,
        }


def _classify(im: Image.Image, name: str) -> str:
    frames = getattr(im, "n_frames", 1)
    if frames > 1:
        return "animated"
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        return "alpha"
    # 少色图（图标 / 线稿 / 纯文字截图）走 PNG 调色板更清晰
    colors = im.getcolors(maxcolors=4096)
    if colors is not None and len(colors) <= 256:
        return "graphic"
    return "photo"


def _read_images(zin: zipfile.ZipFile) -> list[ImageInfo]:
    out = []
    for name in zin.namelist():
        if not name.startswith(MEDIA_PREFIX):
            continue
        data = zin.read(name)
        try:
            im = Image.open(io.BytesIO(data))
            kind = _classify(im, name)
            w, h = im.size
            out.append(ImageInfo(
                name=name, kind=kind, width=w, height=h,
                source_size=len(data), frames=getattr(im, "n_frames", 1),
                source_bytes=data,
            ))
        except Exception:
            # 非图片媒体（嵌入对象等）原样保留
            continue
    return out


def analyze_docx(path: str) -> dict:
    """只读分析：返回体积画像，不做任何压缩。"""
    with zipfile.ZipFile(path) as z:
        images = _read_images(z)
        total = os.path.getsize(path)
        by_kind: dict[str, dict] = {}
        for im in images:
            bucket = by_kind.setdefault(im.kind, {"count": 0, "bytes": 0})
            bucket["count"] += 1
            bucket["bytes"] += im.source_size
        media_bytes = sum(i.source_size for i in images)
        return {
            "total_size": total,
            "media_size": media_bytes,
            "image_count": len(images),
            "by_kind": by_kind,
            "images": [i.as_dict() for i in images],
        }


# ---------- 编码阶梯 ----------

@dataclass
class Level:
    label: str
    cost: float          # 相对上一级的视觉代价（越大越不愿降）
    encode: Callable[[Image.Image], tuple[str, bytes, str]]
    # encode(im) -> (new_ext, encoded_bytes, content_type)


def _jpeg_level(q: int, cost: float) -> Level:
    def enc(im: Image.Image):
        buf = io.BytesIO()
        im.convert("RGB").save(buf, "JPEG", quality=q, optimize=True, progressive=True)
        return ".jpeg", buf.getvalue(), "image/jpeg"
    return Level(f"JPEG q{q}", cost, enc)


def _jpeg_scaled_level(scale: float, cost: float) -> Level:
    def enc(im: Image.Image):
        rgb = im.convert("RGB")
        size = (max(1, int(im.width * scale)), max(1, int(im.height * scale)))
        buf = io.BytesIO()
        rgb.resize(size, Image.LANCZOS).save(buf, "JPEG", quality=70, optimize=True, progressive=True)
        return ".jpeg", buf.getvalue(), "image/jpeg"
    return Level(f"JPEG scale{scale}", cost, enc)


def _png_level(colors: int, cost: float, keep_alpha: bool) -> Level:
    def enc(im: Image.Image):
        buf = io.BytesIO()
        src = im.convert("RGBA") if keep_alpha else im.convert("RGB")
        q = src.quantize(colors=colors, method=Image.MEDIANCUT)
        q.save(buf, "PNG", optimize=True)
        return ".png", buf.getvalue(), "image/png"
    return Level(f"PNG {colors}色", cost, enc)


def _gif_level(colors: int, scale: float, cost: float) -> Level:
    def enc(im: Image.Image):
        frames = [f.convert("RGB") for f in ImageSequence.Iterator(im)]
        size = (max(1, int(im.width * scale)), max(1, int(im.height * scale)))
        paletted = []
        for f in frames:
            pf = f if size == im.size else f.resize(size, Image.LANCZOS)
            paletted.append(pf.quantize(colors=colors, method=Image.MEDIANCUT))
        buf = io.BytesIO()
        duration = im.info.get("duration", 100)
        paletted[0].save(buf, "GIF", save_all=True, append_images=paletted[1:],
                         optimize=True, duration=duration, loop=im.info.get("loop", 0))
        return ".gif", buf.getvalue(), "image/gif"
    return Level(f"GIF {colors}色 scale{scale}", cost, enc)


def build_ladder(im: ImageInfo) -> list[Level]:
    """每张图从「原样」开始的可降级阶梯。第 0 级恒为原始字节。"""
    ladder: list[Level] = []

    def original(_: Image.Image):
        return (os.path.splitext(im.name)[1].lower(), im.source_bytes,
                {"jpeg": "image/jpeg", "jpg": "image/jpeg", "png": "image/png",
                 "gif": "image/gif"}.get(os.path.splitext(im.name)[1].lower(), "application/octet-stream"))

    ladder.append(Level("原始", 0.0, original))

    if im.kind == "photo":
        prev = 100
        for q in PHOTO_QUALITIES:
            ladder.append(_jpeg_level(q, cost=(prev - q) * 1.0))
            prev = q
        for s in PHOTO_SCALES:
            ladder.append(_jpeg_scaled_level(s, cost=12.0))
    elif im.kind == "graphic":
        for n, c in enumerate(GRAPHIC_COLORS):
            ladder.append(_png_level(c, cost=3.0 if n else 2.0, keep_alpha=False))
        for s in [0.85, 0.7, 0.55]:
            ladder.append(_jpeg_scaled_level(s, cost=15.0))
    elif im.kind == "alpha":
        for n, c in enumerate(ALPHA_COLORS):
            ladder.append(_png_level(c, cost=3.0 if n else 2.0, keep_alpha=True))
    elif im.kind == "animated":
        ladder.append(_gif_level(128, 1.0, cost=8.0))
        ladder.append(_gif_level(64, 1.0, cost=8.0))
        ladder.append(_gif_level(64, 0.85, cost=12.0))
        ladder.append(_gif_level(64, 0.72, cost=12.0))
        ladder.append(_gif_level(32, 0.72, cost=10.0))
    return ladder


# ---------- 主流程 ----------

def compress_docx(
    src: str,
    dst: str,
    target_mb: float,
    progress: ProgressCb = None,
) -> dict:
    """
    把 docx 压到 target_mb 以下，返回统计信息。
    若达不到目标（受画质底线约束），返回可达到的最小体积并在 result['warning'] 说明。
    """
    if os.path.abspath(src) == os.path.abspath(dst):
        raise ValueError("输出路径不能与输入路径相同，避免覆盖原文件")

    with zipfile.ZipFile(src) as zin:
        infos = _read_images(zin)
        other_parts = [(item, zin.read(item.filename)) for item in zin.infolist()
                       if item.filename not in {i.name for i in infos}]
        total_src = os.path.getsize(src)

        target_bytes = int(target_mb * 1024 * 1024 * SAFETY_RATIO)
        fixed_overhead = sum(len(data) for _, data in other_parts)

        # 每张图的当前等级与缓存
        ladders = {i.name: build_ladder(i) for i in infos}
        current_idx = {i.name: 0 for i in infos}
        cache: dict[tuple[str, int], tuple[str, bytes, str]] = {}

        def size_of(name: str, idx: int) -> int:
            key = (name, idx)
            if key not in cache:
                info = next(i for i in infos if i.name == name)
                lvl = ladders[name][idx]
                with Image.open(io.BytesIO(info.source_bytes)) as im:
                    cache[key] = lvl.encode(im)
            return len(cache[key][1])

        total_media = sum(size_of(i.name, 0) for i in infos)
        current_total = fixed_overhead + total_media

        steps = 0
        if progress:
            progress("搜索最优画质", 0, 100)

        # 逐图边际贪心：每次降一级「省字节 / 画质代价」最大的图
        while current_total > target_bytes:
            best = None  # (ratio, name, saved, cost)
            for info in infos:
                name = info.name
                idx = current_idx[name]
                if idx + 1 >= len(ladders[name]):
                    continue
                cur = size_of(name, idx)
                nxt = size_of(name, idx + 1)
                saved = cur - nxt
                if saved <= 0:      # 防增大：这一级没省空间，跳过
                    continue
                cost = ladders[name][idx + 1].cost
                if cost <= 0:
                    continue
                ratio = saved / cost
                if best is None or ratio > best[0]:
                    best = (ratio, name, saved, cost)

            if best is None:
                break  # 所有图都降到底了仍超标
            _, name, saved, _ = best
            current_idx[name] += 1
            current_total -= saved
            steps += 1
            if progress and steps % 5 == 0:
                pct = min(99, int(100 * (1 - (current_total - target_bytes) /
                                         max(1, total_src - target_bytes))))
                progress("搜索最优画质", pct, 100)

        if progress:
            progress("写入文档", 100, 100)

        # 组装输出：映射 原名 -> (新名, bytes, content_type)
        mapping: dict[str, tuple[str, bytes, str]] = {}
        for info in infos:
            ext, blob, ct = cache.get((info.name, current_idx[info.name])) or \
                ladders[info.name][current_idx[info.name]].encode(
                    Image.open(io.BytesIO(info.source_bytes)))
            stem = info.name[len(MEDIA_PREFIX):].rsplit(".", 1)[0]
            mapping[info.name] = (f"{MEDIA_PREFIX}{stem}{ext}", blob, ct)

        def fix_rels(s: str) -> str:
            for old, (new, _, _) in mapping.items():
                if old == new:
                    continue
                old_rel = "media/" + old[len(MEDIA_PREFIX):]
                new_rel = "media/" + new[len(MEDIA_PREFIX):]
                s = s.replace(f'Target="{old_rel}"', f'Target="{new_rel}"')
            return s

        def fix_ct(s: str) -> str:
            import re
            for old, (new, _, ct) in mapping.items():
                if old == new:
                    continue
                # 路径与 ContentType 一起改（Override 声明）
                pattern = re.compile(
                    r'PartName="/' + re.escape(old) + r'"\s+ContentType="[^"]*"')
                s = pattern.sub(lambda m: f'PartName="/{new}" ContentType="{ct}"', s)
            # 兜底：若有 jpeg 输出却无任何 jpeg 声明，在 <Types ...> 根标签后补 Default。
            # 不能用 find(">")——那会命中 XML 声明的 ?>，把 Default 插到根元素外。
            if any(new.lower().endswith((".jpeg", ".jpg")) for new, _, _ in mapping.values()):
                if 'Extension="jpeg"' not in s and 'Extension="jpg"' not in s:
                    m = re.search(r"<Types\b[^>]*>", s)
                    if m:
                        s = (s[:m.end()] +
                             '<Default Extension="jpeg" ContentType="image/jpeg" />' +
                             s[m.end():])
            return s

        with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zout:
            for item, data in other_parts:
                if item.filename == RELS_PART:
                    data = fix_rels(data.decode("utf-8")).encode("utf-8")
                elif item.filename == CT_PART:
                    data = fix_ct(data.decode("utf-8")).encode("utf-8")
                zout.writestr(item, data)
            for info in infos:
                new_name, blob, _ = mapping[info.name]
                zout.writestr(new_name, blob)

        out_size = os.path.getsize(dst)
        result = {
            "source_size": total_src,
            "result_size": out_size,
            "target_size": int(target_mb * 1024 * 1024),
            "image_count": len(infos),
            "steps": steps,
            "reduction": 1 - out_size / total_src,
            "achieved": out_size <= target_mb * 1024 * 1024,
        }
        if not result["achieved"]:
            result["warning"] = (
                f"已在可接受画质底线内压到最小，仍略高于目标。"
                f"最小可达约 {out_size/1024/1024:.2f} MB。"
            )
        return result


def verify_docx(path: str) -> dict:
    """交付前自检：zip 完整、引用不断、格式声明匹配、图片可解码。"""
    import re
    import xml.etree.ElementTree as ET
    problems = []
    with zipfile.ZipFile(path) as z:
        bad = z.testzip()
        if bad:
            problems.append(f"损坏条目: {bad}")
        names = set(z.namelist())

        # XML 必须能解析（防止 Default 声明被插到根元素外）
        try:
            ET.fromstring(z.read(CT_PART))
        except Exception as e:
            problems.append(f"[Content_Types].xml 结构损坏: {e}")
        try:
            ET.fromstring(z.read(RELS_PART))
        except Exception as e:
            problems.append(f"document.xml.rels 结构损坏: {e}")

        rels = z.read(RELS_PART).decode("utf-8", "ignore")
        targets = re.findall(r'Target="media/([^"]+)"', rels)
        for t in targets:
            if MEDIA_PREFIX + t not in names:
                problems.append(f"断链引用: {t}")
        ct = z.read(CT_PART).decode("utf-8", "ignore")
        declared = set(re.findall(r'PartName="/(word/media/[^"]+)"', ct))
        for n in names:
            if not n.startswith(MEDIA_PREFIX):
                continue
            try:
                Image.open(io.BytesIO(z.read(n))).verify()
            except Exception as e:
                problems.append(f"图片无法解码: {n} ({e})")
            ext = n.rsplit(".", 1)[-1].lower()
            want = {"jpeg": "image/jpeg", "jpg": "image/jpeg", "png": "image/png",
                    "gif": "image/gif"}.get(ext)
            if want:
                has_override = f'PartName="/{n}" ContentType="{want}"' in ct
                has_default = f'Extension="{ext}"' in ct and f'ContentType="{want}"' in ct
                if not has_override and not has_default:
                    problems.append(f"格式声明缺失: {n}")
        for d in declared - names:
            problems.append(f"孤立声明(文件不存在): {d}")
    return {"ok": len(problems) == 0, "problems": problems[:20]}
