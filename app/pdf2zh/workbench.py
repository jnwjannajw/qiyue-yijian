"""Desktop status, PDF previews and result metadata; no translation requests."""
import base64
import hashlib
from datetime import datetime, timedelta, timezone
from collections import OrderedDict
from threading import BoundedSemaphore
import html
import json
import os
from pathlib import Path
from threading import RLock
from time import monotonic, sleep
import uuid

import pymupdf

_lock = RLock()
_last_write = 0.0
_task_started = None
_last_change = None
_status = {"state": "ready", "message": "已就绪 · 可以开始翻译", "progress": 0}


def write_json(name, value):
    data = os.environ.get("PDF2ZH_DATA_DIR")
    if not data:
        return
    path = Path(data) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        for attempt in range(6):
            try:
                temporary.replace(path)
                break
            except PermissionError:
                if attempt == 5: raise
                sleep(.02 * (attempt+1))
    finally:
        try: temporary.unlink(missing_ok=True)
        except OSError: pass


def publish_status(state, message, progress=0, force=True, stage=None, detail=None):
    global _last_write, _task_started, _last_change
    now = monotonic()
    with _lock:
        if state == "preparing" and _status.get("state") not in ("preparing", "running", "stopping"):
            _task_started = now
            _last_change = now
        if progress != _status.get("progress") or message != _status.get("message"):
            _last_change = now
        if stage is None:
            stage = {"ready":"就绪", "preparing":"准备文档", "completed":"已完成", "failed":"失败", "cancelled":"已停止", "stopping":"正在停止"}.get(state)
            if stage is None:
                stage = "生成 PDF" if "生成" in message else ("识别版面" if "识别" in message else ("翻译正文" if "翻译" in message or "已完成" in message else "处理中"))
        _status.update(state=state, message=message, progress=progress, stage=stage,
                       elapsed=round(now-_task_started,1) if _task_started is not None else 0,
                       idle=round(now-_last_change,1) if _last_change is not None else 0,
                       detail=detail or {})
        if force or now - _last_write > 0.25:
            try:
                write_json("task-status.json", _status)
                _last_write = now
            except OSError:
                # UI telemetry must never turn a completed translation into a failure.
                import logging
                logging.getLogger(__name__).warning("Status update deferred: status file unavailable")


def save_results(documents):
    write_json("last-results.json", documents)


def load_results():
    try:
        data = os.environ.get("PDF2ZH_DATA_DIR")
        if data:
            result = json.loads((Path(data) / "last-results.json").read_text(encoding="utf-8"))
            return {kind: str(Path(path).resolve()) for kind, path in result.items()
                    if kind in ("source", "mono", "dual") and path and Path(path).is_file()}
    except (OSError, ValueError, TypeError):
        pass
    return {}


_image_cache = OrderedDict()
_image_bytes = 0
_IMAGE_BUDGET = 32 * 1024 * 1024
_render_slots = BoundedSemaphore(2)


def _page_image(path, modified, size, page, scale=1.8):
    global _image_bytes
    scale = max(1.0, min(3.2, float(scale)))
    key = (path, modified, size, page, scale)
    with _lock:
        if key in _image_cache:
            _image_cache.move_to_end(key)
            return _image_cache[key]
    with _render_slots, pymupdf.open(path) as document:
        item = document[page]
        factor = min(scale, (3200 if scale > 1.8 else 2200) / max(item.rect.width, item.rect.height))
        data = item.get_pixmap(matrix=pymupdf.Matrix(factor, factor), alpha=False).tobytes("png")
    with _lock:
        if key not in _image_cache and len(data) <= _IMAGE_BUDGET:
            while _image_cache and (_image_bytes+len(data)>_IMAGE_BUDGET or len(_image_cache)>=24):
                _, old = _image_cache.popitem(last=False)
                _image_bytes -= len(old)
            _image_cache[key] = data
            _image_bytes += len(data)
    return data


_preview_files = {}
_preview_tokens = {}


def preview_page_bytes(token, page, scale=1.8):
    entry = _preview_files.get(token)
    if entry is None:
        raise ValueError("预览已失效，请重新打开文档")
    path, modified, size = entry
    file = Path(path)
    info = file.stat()
    if (info.st_mtime_ns, info.st_size) != (modified, size):
        raise ValueError("文档已更改，请重新打开")
    return _page_image(path, modified, size, page - 1, scale)


def reading_position(token, value=None):
    entry = _preview_files.get(token)
    if not entry:
        raise ValueError("Unknown document")
    key = hashlib.sha256(repr((Path(entry[0]).name, entry[1], entry[2])).encode()).hexdigest()
    root = Path(os.environ.get("PDF2ZH_DATA_DIR", output_fallback()))
    path = root / "reading-positions.json"
    with _lock:
        try:
            records = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            records = {}
        if value is not None:
            clean = {"page": max(1, min(100000, int(value.get("page", 1)))),
                     "offset": max(0, min(1, float(value.get("offset", 0)))),
                     "zoom": max(50, min(200, float(value.get("zoom", 100)))),
                     "mode": value.get("mode") if value.get("mode") in ("width", "page", "manual") else "width"}
            records.pop(key, None)
            records[key] = clean
            write_json("reading-positions.json", dict(list(records.items())[-256:]))
            return clean
        return records.get(key, {})


def output_fallback():
    return str(Path.cwd())


def install_preview_routes(app):
    if getattr(app.state, "pdf2zh_preview_installed", False):
        return
    from fastapi import HTTPException
    from fastapi.responses import Response
    def page_image(token: str, page: int, scale: float = 1.8):
        try:
            if page < 1:
                raise ValueError("Invalid page")
            return Response(preview_page_bytes(token, page, scale), media_type="image/png",
                            headers={"Cache-Control": "private, max-age=3600"})
        except (ValueError, IndexError, OSError, RuntimeError):
            raise HTTPException(status_code=404, detail="预览页面不存在或已失效")
    def read_position(token: str):
        try: return reading_position(token)
        except ValueError: raise HTTPException(status_code=404)
    def save_position(token: str, value: dict):
        try: return reading_position(token, value)
        except (ValueError, TypeError, OverflowError): raise HTTPException(status_code=400)
    def current_status():
        with _lock:
            value=dict(_status)
            if value.get('state') in ('preparing','running','stopping'):
                value['elapsed']=round(monotonic()-_task_started,1) if _task_started else 0
                value['idle']=round(monotonic()-_last_change,1) if _last_change else 0
            return value
    app.add_api_route("/pdf2zh-status",current_status,methods=["GET"])
    app.add_api_route("/pdf2zh-reading/{token}", read_position, methods=["GET"])
    app.add_api_route("/pdf2zh-reading/{token}", save_position, methods=["POST"])
    app.add_api_route("/pdf2zh-preview/{token}/{page}.png", page_image, methods=["GET"])
    app.state.pdf2zh_preview_installed = True


def render_preview(documents, kind="source", page=1, zoom=100):
    path = (documents or {}).get(kind)
    if not path or not Path(path).is_file():
        label = {"source": "添加 PDF 后，即可浏览原文", "mono": "翻译完成后，即可查看译文", "dual": "翻译完成后，即可查看双语对照"}.get(kind, "请选择文档")
        return '<div class="preview-empty"><span>PDF</span><p>' + label + '</p></div>', 1, "暂无文档"
    try:
        file = Path(path).resolve()
        with pymupdf.open(file) as document:
            total = len(document)
            if not total or document.needs_pass:
                raise ValueError("PDF 无页面或需要密码")
            dimensions = [(p.rect.width, p.rect.height) for p in document]
        zoom = max(50, min(int(zoom or 100), 200))
        info = file.stat()
        entry = (str(file), info.st_mtime_ns, info.st_size)
        with _lock:
            token = _preview_tokens.setdefault(entry, uuid.uuid4().hex)
            _preview_files[token] = entry
        pages = []
        for index, (width, height) in enumerate(dimensions, 1):
            pages.append(f'<figure class="pdf-continuous-page" data-page="{index}" style="width:var(--pdf-zoom);">'
                         f'<img draggable="false" alt="PDF 第 {index} 页" loading="lazy" decoding="async" '
                         f'width="{int(width)}" height="{int(height)}" '
                         f'style="aspect-ratio:{width}/{height};width:100%;height:auto;max-width:none" '
                         f'data-page-src="/pdf2zh-preview/{token}/{index}.png" src="/pdf2zh-preview/{token}/{index}.png">'
                         f'<figcaption>第 {index} / {total} 页</figcaption></figure>')
        markup = (f'<div class="pdf-page-stage" tabindex="0" aria-label="论文连续阅读区，可向下滚动" '
                  f'data-pdf-total="{total}" data-reading-group="{hashlib.sha256(str((documents or {}).get("source", path)).encode()).hexdigest()}" data-document="{token}" style="--pdf-zoom:{zoom}%">'
                  + ''.join(pages) + '</div>')
        return markup, 1, f"共 {total} 页 · 向下滚动连续阅读"
    except (OSError, ValueError, RuntimeError):
        return '<div class="preview-empty"><p>无法预览该 PDF，请检查文件是否完整或需要密码。</p></div>', 1, "预览不可用"


def result_summary(documents):
    rows = []
    for kind, label in (("mono", "译文版"), ("dual", "双语对照版")):
        path = Path(documents[kind])
        info = path.stat()
        with pymupdf.open(path) as pdf:
            pages = len(pdf)
        size = f"{info.st_size / 1024:.0f} KB" if info.st_size < 1024**2 else f"{info.st_size / 1024**2:.1f} MB"
        stamp = datetime.fromtimestamp(info.st_mtime, timezone(timedelta(hours=8))).strftime("%m-%d %H:%M")
        rows.append(f'<div class="result-meta"><div><strong>{label}</strong><div class="result-name" title="{html.escape(path.name, quote=True)}">{html.escape(path.name)}</div><small>{pages} 页 · {size} · {stamp}</small></div><div class="result-links"><button type="button" data-result-open="{kind}">打开文件</button><button type="button" data-result-folder="{kind}">所在文件夹</button></div></div>')
    return '<div class="export-result-heading">导出结果</div><div class="result-meta-grid">' + ''.join(rows) + '</div>'
