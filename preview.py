#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""打印预览仓库：一次解析，预览与打印用同一份文件。

为什么要有这一层：
1. Web 与 App 各自渲染 PDF 会出现字体、页数、比例差异，用户看到 12 页、实际打 11 页；
2. Office 文件如果预览时转一次、打印时再转一次，分页会变，必须锁定同一份 PDF；
3. 打印前要能校验「用户确认的」就是「即将打印的」，靠 SHA-256 比对。

存储结构（data/previews/<preview_id>/）：
    source.pdf      原始文件（PDF 原样保存，图片也原样保存）
    meta.json       页数、纸张尺寸、哈希、过期时间
    page_001.png    按需渲染的整页图（懒生成，删目录即回收）
    thumb_001.jpg   缩略图

PDF 解析优先用 PyMuPDF；未安装时降级到镜像自带的 poppler（pdfinfo / pdftoppm），
保证老镜像或本地裸跑也能工作。
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import config

try:  # PyMuPDF 是可选依赖，缺失时走 poppler 分支
    import fitz  # type: ignore
except Exception:  # pragma: no cover - 取决于运行环境
    fitz = None

_LOCK = threading.RLock()
# V1.4 F-50：渲染并发信号量。此前创建/删除目录与渲染共用一把全局锁，
# 一个慢渲染会阻塞所有预览接口；现在只有目录结构操作持 _LOCK，渲染只受并发数约束。
_RENDER_SEM = threading.BoundedSemaphore(max(1, config.PREVIEW_MAX_CONCURRENT))
_slow_renders = 0
ID_RE = re.compile(r"^pv_[0-9a-f]{16}$")
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tif", ".tiff", ".webp"}
PDF_EXT = {".pdf"}
MM_PER_PT = 25.4 / 72.0
A4_MM = (210.0, 297.0)


class PreviewError(Exception):
    """带错误码的预览异常，由 app.py 转成统一错误结构。"""

    def __init__(self, code: str, message: str, status: int = 400, extra: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.extra = extra or {}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _root(pid: str) -> Path:
    if not ID_RE.match(pid or ""):
        raise PreviewError("preview_not_found", "预览不存在或已过期", 404)
    return config.PREVIEWS_DIR / pid


def _source_path(pid: str, fmt: str) -> Path:
    d = _root(pid)
    for p in d.glob("source.*"):
        return p
    return d / ("source.pdf" if fmt == "pdf" else "source.bin")


def kind_of(filename: str, data: bytes) -> str:
    """pdf / image / unsupported。以扩展名为主，头部字节兜底。"""
    suffix = Path(filename or "").suffix.lower()
    if suffix in PDF_EXT or data[:5] == b"%PDF-":
        return "pdf"
    if suffix in IMAGE_EXT:
        return "image"
    head = data[:16]
    if head.startswith(b"\x89PNG") or head[:2] == b"\xff\xd8" or head[:2] == b"BM" \
            or head[:4] in (b"GIF8", b"II*\x00", b"MM\x00*"):
        return "image"
    return "unsupported"


# ---------------------------------------------------------------- 解析

def _page_sizes_fitz(path: Path) -> tuple[int, list[tuple[float, float]]]:
    doc = fitz.open(str(path))
    try:
        count = doc.page_count
        sizes = []
        for i in range(min(count, 50)):
            r = doc.load_page(i).rect
            sizes.append((round(r.width * MM_PER_PT, 1), round(r.height * MM_PER_PT, 1)))
        return count, sizes
    finally:
        doc.close()


def _page_sizes_poppler(path: Path) -> tuple[int, list[tuple[float, float]]]:
    r = subprocess.run(["pdfinfo", str(path)], capture_output=True, text=True, timeout=20)
    if r.returncode != 0:
        raise PreviewError("preview_failed", "PDF 解析失败", 422)
    count = 0
    sizes = []
    for line in r.stdout.splitlines():
        if line.startswith("Pages:"):
            count = int(line.split()[1])
        elif line.startswith("Page size:") and not sizes:
            parts = line.replace("Page size:", "").split()
            if len(parts) >= 3:
                w = float(parts[0]) * 25.4 / 72
                h = float(parts[2]) * 25.4 / 72
                sizes.append((round(w, 1), round(h, 1)))
    return count, sizes


def _safe_pixmap(page, dpi: int):
    """按 DPI 渲染页面；像素总量超过 PREVIEW_MAX_PAGE_PIXELS 时自动调低 DPI。"""
    rect = page.rect
    zoom = dpi / 72.0
    pixels = rect.width * zoom * rect.height * zoom
    max_px = max(1, config.PREVIEW_MAX_PAGE_PIXELS)
    if pixels > max_px:
        zoom *= (max_px / pixels) ** 0.5
    return page.get_pixmap(matrix=fitz.Matrix(zoom, zoom))


def _analyze(pid: str, filename: str, src: Path, kind: str, size: int,
             orientation: str = "") -> dict:
    sha = hashlib.sha256(src.read_bytes()).hexdigest()
    created = _now()
    expires = created + timedelta(hours=config.PREVIEW_TTL_HOURS)
    meta = {
        "preview_id": pid,
        "filename": filename,
        "format": kind,
        "sha256": sha,
        "size": size,
        "page_count": 1,
        "page_size": {"width_mm": A4_MM[0], "height_mm": A4_MM[1]},
        "mixed_sizes": False,
        "created_at": _iso(created),
        "expires_at": _iso(expires),
        "server_version": config.VERSION,
    }

    if kind == "pdf":
        try:
            count, sizes = (_page_sizes_fitz(src) if fitz
                            else _page_sizes_poppler(src))
        except PreviewError:
            raise
        except Exception as exc:
            raise PreviewError("preview_failed", f"PDF 解析失败：{exc}"[:200], 422)
        if count <= 0:
            raise PreviewError("preview_failed", "PDF 没有可预览页面", 422)
        if count > config.MAX_PDF_PAGES:
            raise PreviewError("too_many_pages",
                               f"PDF 共 {count} 页，超过上限 {config.MAX_PDF_PAGES} 页", 413)
        meta["page_count"] = count
        if sizes:
            meta["page_size"] = {"width_mm": sizes[0][0], "height_mm": sizes[0][1]}
            meta["mixed_sizes"] = len({s for s in sizes}) > 1
        meta["orientation"] = "landscape" if meta["page_size"]["width_mm"] > meta["page_size"]["height_mm"] else "portrait"
        if fitz:  # F-52：给前端统一旋转信息
            try:
                d = fitz.open(str(src))
                try:
                    meta["rotation"] = int(d.load_page(0).rotation or 0)
                finally:
                    d.close()
            except Exception:
                meta["rotation"] = 0

    elif kind == "image":
        meta["page_count"] = 1
        # 图片打印默认按 A4 适配，所以预览纸张按 A4 报告，另附原始像素与物理尺寸
        iw, ih = 0.0, 0.0
        if fitz:
            try:
                d = fitz.open(str(src))
                try:
                    r = d.load_page(0).rect
                    iw, ih = float(r.width), float(r.height)
                    meta["native_size_mm"] = {
                        "width_mm": round(iw * MM_PER_PT, 1),
                        "height_mm": round(ih * MM_PER_PT, 1),
                    }
                finally:
                    d.close()
            except Exception:
                pass
        meta["format"] = "image"
        # F-56：按图片宽高自动判定版向（宽 > 高 → 横版），orientation 参数可覆盖
        auto = "landscape" if iw > ih else "portrait"
        meta["orientation_auto"] = auto
        meta["orientation"] = orientation if orientation in ("portrait", "landscape") else auto
        meta["pdf_orientation"] = meta["orientation"]
        meta["page_size"] = ({"width_mm": A4_MM[1], "height_mm": A4_MM[0]}
                             if meta["pdf_orientation"] == "landscape"
                             else {"width_mm": A4_MM[0], "height_mm": A4_MM[1]})
    else:
        raise PreviewError("unsupported_format",
                           "仅支持 PDF 与图片（PNG/JPG/BMP/GIF/TIFF/WebP）预览；"
                           "Word / Excel / PPT 请先转成 PDF", 415)
    return meta


# ---------------------------------------------------------------- 对外接口

def _dir_size_mb(root: Path) -> float:
    total = 0
    if root.exists():
        for d in root.iterdir():
            if d.is_dir():
                total += sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
    return total / 1024 / 1024


def _count_client(client: str) -> int:
    if not client:
        return 0
    n = 0
    for d in config.PREVIEWS_DIR.iterdir():
        mf = d / "meta.json"
        if not d.is_dir() or not mf.exists():
            continue
        try:
            if json.loads(mf.read_text(encoding="utf-8")).get("client") == client:
                n += 1
        except (OSError, ValueError):
            continue
    return n


def create(filename: str, data: bytes, client: str = "", orientation: str = "") -> dict:
    if orientation and orientation not in ("portrait", "landscape"):
        raise PreviewError("invalid_parameter",
                           "orientation 仅支持 portrait / landscape", 400)
    if not data:
        raise PreviewError("invalid_parameter", "文件内容为空", 400)
    if len(data) > config.PREVIEW_MAX_FILE_MB * 1024 * 1024:
        raise PreviewError("payload_too_large",
                           f"文件超过 {config.PREVIEW_MAX_FILE_MB:.0f} MB 上限", 413)
    # F-50：磁盘预检 + 目录总占用 + 单来源数量限制
    free_mb = shutil.disk_usage(config.BASE_DIR).free / 1024 / 1024
    if free_mb < 50:
        raise PreviewError("storage_unavailable",
                           f"存储空间不足（剩余 {free_mb:.0f} MB），已拒绝创建预览", 503)
    with _LOCK:
        if _dir_size_mb(config.PREVIEWS_DIR) > config.PREVIEW_MAX_TOTAL_MB:
            raise PreviewError("storage_unavailable",
                               f"预览目录占用超过 {config.PREVIEW_MAX_TOTAL_MB:.0f} MB 软上限，"
                               "请等待过期清理后再试", 503)
        if config.PREVIEW_MAX_PER_CLIENT > 0 and _count_client(client) >= config.PREVIEW_MAX_PER_CLIENT:
            raise PreviewError("too_many_previews",
                               f"同一来源最多同时保留 {config.PREVIEW_MAX_PER_CLIENT} 个预览，"
                               "旧的过期后即可新建", 429)
        kind = kind_of(filename, data)
        if kind == "unsupported":
            raise PreviewError("unsupported_format",
                               "仅支持 PDF 与图片预览；Word / Excel / PPT 请先转成 PDF", 415)

        pid = "pv_" + uuid.uuid4().hex[:16]
        d = config.PREVIEWS_DIR / pid
        d.mkdir(parents=True, exist_ok=True)
        ext = Path(filename or "").suffix.lower() or (".pdf" if kind == "pdf" else ".img")
        src = d / ("source" + ext)
        src.write_bytes(data)
        try:
            meta = _analyze(pid, filename or src.name, src, kind, len(data),
                            orientation=orientation)
        except Exception:
            shutil.rmtree(d, ignore_errors=True)
            raise
        if client:
            meta["client"] = client[:64]
        (d / "meta.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta


def get(pid: str, allow_expired: bool = False) -> dict:
    d = _root(pid)
    meta_file = d / "meta.json"
    if not meta_file.exists():
        raise PreviewError("preview_not_found", "预览不存在或已被清理", 404)
    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    if not allow_expired:
        exp = meta.get("expires_at", "")
        try:
            if datetime.strptime(exp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) < _now():
                raise PreviewError("preview_expired", "预览已过期，请重新上传文件", 410)
        except ValueError:
            pass
    meta["source_path"] = str(_source_path(pid, meta.get("format", "pdf")))
    return meta


def source_bytes(pid: str) -> tuple[bytes, dict]:
    meta = get(pid)
    path = Path(meta["source_path"])
    if not path.exists():
        raise PreviewError("preview_not_found", "预览文件已丢失，请重新上传", 404)
    return path.read_bytes(), meta


def render_page(pid: str, page_no: int, dpi: int = 0) -> bytes:
    """整页 PNG，带磁盘缓存，重复查看不重复渲染。"""
    meta = get(pid)
    if page_no < 1 or page_no > meta["page_count"]:
        raise PreviewError("invalid_parameter",
                           f"页码超出范围（共 {meta['page_count']} 页）", 400)
    d = _root(pid)
    cache = d / f"page_{page_no:03d}.png"
    try:
        if cache.exists() and cache.stat().st_size > 0:
            return cache.read_bytes()
    except OSError:
        raise PreviewError("preview_not_found", "预览已被清理，请重新上传", 404)
    if not fitz:
        raise PreviewError("preview_unsupported", "当前环境缺少 PyMuPDF，无法渲染页面", 501)
    started = time.monotonic()
    try:
        with _RENDER_SEM:
            doc = fitz.open(meta["source_path"])
            try:
                page = doc.load_page(page_no - 1)
                pix = _safe_pixmap(page, dpi or config.PREVIEW_RENDER_DPI)
                data = pix.tobytes("png")
            finally:
                doc.close()
    except PreviewError:
        raise
    except FileNotFoundError:
        raise PreviewError("preview_not_found", "预览已被清理，请重新上传", 404)
    except Exception as exc:
        # F-50：异常文件只让当前页失败，不影响服务与其他预览
        raise PreviewError("preview_failed", f"页面渲染失败：{exc}"[:200], 422)
    elapsed = time.monotonic() - started
    if elapsed > config.PREVIEW_RENDER_TIMEOUT_SECONDS:
        global _slow_renders
        with _LOCK:
            _slow_renders += 1
        print(f"[PREVIEW] 慢渲染告警: {pid} 第{page_no}页耗时 {elapsed:.1f}s", flush=True)
    with _LOCK:
        try:
            cache.write_bytes(data)
        except OSError:
            pass  # 目录可能刚被清理，本次仍返回结果
    return data


def render_thumb(pid: str, page_no: int, width: int = 170) -> bytes:
    meta = get(pid)
    if page_no < 1 or page_no > meta["page_count"]:
        raise PreviewError("invalid_parameter", "页码超出范围", 400)
    d = _root(pid)
    cache = d / f"thumb_{page_no:03d}.jpg"
    try:
        if cache.exists() and cache.stat().st_size > 0:
            return cache.read_bytes()
    except OSError:
        raise PreviewError("preview_not_found", "预览已被清理，请重新上传", 404)
    if not fitz:
        raise PreviewError("preview_unsupported", "当前环境缺少 PyMuPDF，无法生成缩略图", 501)
    try:
        with _RENDER_SEM:
            doc = fitz.open(meta["source_path"])
            try:
                page = doc.load_page(page_no - 1)
                zoom = max(0.05, width / max(1.0, page.rect.width))
                pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom))
                try:
                    data = pix.tobytes("jpg", jpg_quality=75)
                except Exception:
                    # 个别 PyMuPDF 构建不带 jpeg 编码，退化为 png
                    data = pix.tobytes("png")
            finally:
                doc.close()
    except PreviewError:
        raise
    except FileNotFoundError:
        raise PreviewError("preview_not_found", "预览已被清理，请重新上传", 404)
    except Exception as exc:
        raise PreviewError("preview_failed", f"缩略图生成失败：{exc}"[:200], 422)
    with _LOCK:
        try:
            cache.write_bytes(data)
        except OSError:
            pass
    return data


def document_pdf(pid: str) -> tuple[bytes, str]:
    """返回给打印/下载用的 PDF。图片会按 A4 排版成 PDF，PDF 原样返回。

    V1.4 F-49：图片任务提交打印时固定使用这份 PDF（所见即所印）。
    V1.6 F-56：图片按 meta.pdf_orientation 自动选择横/竖版 A4，
    meta.json 由 _analyze 生成（orientation 参数可覆盖自动判定）。
    """
    meta = get(pid)
    src = Path(meta["source_path"])
    if meta["format"] == "pdf":
        return src.read_bytes(), f"preview-{pid}.pdf"
    if not fitz:
        raise PreviewError("preview_unsupported", "当前环境缺少 PyMuPDF，无法把图片转成 PDF", 501)
    out = _root(pid) / "document.pdf"
    if not out.exists():
        try:
            landscape = meta.get("pdf_orientation", "portrait") == "landscape"
            pw, ph = (842.0, 595.0) if landscape else (595.0, 842.0)  # A4 @72dpi
            with _RENDER_SEM:
                doc = fitz.open()
                page = doc.new_page(width=pw, height=ph)
                img = fitz.open(str(src))
                try:
                    rect = img.load_page(0).rect
                    iw, ih = float(rect.width), float(rect.height)
                finally:
                    img.close()
                margin = 18.0
                avail_w, avail_h = pw - margin * 2, ph - margin * 2
                scale = min(avail_w / max(iw, 1), avail_h / max(ih, 1))
                w, h = iw * scale, ih * scale
                x0 = (pw - w) / 2
                y0 = (ph - h) / 2
                page.insert_image(fitz.Rect(x0, y0, x0 + w, y0 + h), filename=str(src))
                with _LOCK:
                    doc.save(str(out))
                doc.close()
        except FileNotFoundError:
            raise PreviewError("preview_not_found", "预览已被清理，请重新上传", 404)
        except PreviewError:
            raise
        except Exception as exc:
            raise PreviewError("preview_failed", f"图片转 PDF 失败：{exc}"[:200], 422)
    try:
        return out.read_bytes(), f"preview-{pid}.pdf"
    except OSError:
        raise PreviewError("preview_not_found", "预览已被清理，请重新上传", 404)


def delete(pid: str) -> bool:
    d = _root(pid)
    if not d.exists():
        return False
    with _LOCK:
        shutil.rmtree(d, ignore_errors=True)
    return True


def purge_expired(referenced: set | None = None) -> int:
    """清理过期预览；referenced 为未终结任务引用的 preview_id 集合，跳过不删（F-48）。"""
    referenced = referenced or set()
    removed = 0
    root = config.PREVIEWS_DIR
    if not root.exists():
        return 0
    now = _now()
    with _LOCK:  # 与 create/删除互斥，避免渲染/读取目录时被并发 rmtree
        for d in root.iterdir():
            if not d.is_dir():
                continue
            pid = d.name
            if pid in referenced:
                continue
            meta_file = d / "meta.json"
            try:
                meta = json.loads(meta_file.read_text(encoding="utf-8"))
                exp = datetime.strptime(meta.get("expires_at", ""),
                                        "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            except Exception:
                # 没有 meta 的目录视为脏数据，超过 1 天就清
                try:
                    if now.timestamp() - d.stat().st_mtime > 86400:
                        shutil.rmtree(d, ignore_errors=True)
                        removed += 1
                except OSError:
                    pass
                continue
            if exp < now:
                shutil.rmtree(d, ignore_errors=True)
                removed += 1
    return removed


def stats() -> dict:
    with _LOCK:
        s = {
            "count": 0, "size_mb": 0.0,
            "ttl_hours": config.PREVIEW_TTL_HOURS,
            "engine": "pymupdf" if fitz else "poppler",
            "slow_renders": _slow_renders,
            "max_total_mb": config.PREVIEW_MAX_TOTAL_MB,
            "max_per_client": config.PREVIEW_MAX_PER_CLIENT,
        }
        root = config.PREVIEWS_DIR
        if root.exists():
            for d in root.iterdir():
                if d.is_dir():
                    s["count"] += 1
                    s["size_mb"] += sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
        s["size_mb"] = round(s["size_mb"] / 1024 / 1024, 2)
        return s
