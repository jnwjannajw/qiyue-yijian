"""Desktop status, PDF previews and result metadata; no translation requests."""
import base64
from datetime import datetime, timedelta, timezone
from functools import lru_cache
import html
import json
import os
from pathlib import Path
from threading import RLock
from time import monotonic
import uuid

import pymupdf

_lock = RLock()
_last_write = 0.0
_status = {"state": "ready", "message": "已就绪 · 可以开始翻译", "progress": 0}


def write_json(name, value):
    data = os.environ.get("PDF2ZH_DATA_DIR")
    if not data:
        return
    path = Path(data) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    temporary.replace(path)


def publish_status(state, message, progress=0, force=True):
    global _last_write
    with _lock:
        _status.update(state=state, message=message, progress=progress)
        if force or monotonic() - _last_write > 0.25:
            write_json("task-status.json", _status)
            _last_write = monotonic()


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


@lru_cache(maxsize=24)
def _page_image(path, modified, size, page):
    with pymupdf.open(path) as document:
        item = document[page]
        scale = min(1.8, 2200 / max(item.rect.width, item.rect.height))
        image = item.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
        return base64.b64encode(image.tobytes("png")).decode("ascii")


def render_preview(documents, kind="source", page=1, zoom=100):
    path = (documents or {}).get(kind)
    if not path or not Path(path).is_file():
        label = {"source": "添加 PDF 后，即可浏览原文", "mono": "翻译完成后，即可查看译文", "dual": "翻译完成后，即可查看双语对照"}.get(kind, "请选择文档")
        return '<div class="preview-empty"><span>PDF</span><p>' + label + '</p></div>', 1, "暂无文档"
    try:
        file = Path(path)
        with pymupdf.open(file) as document:
            total = len(document)
            if not total or document.needs_pass:
                raise ValueError("PDF 无页面或需要密码")
        page = max(1, min(int(page or 1), total))
        zoom = max(50, min(int(zoom or 100), 200))
        info = file.stat()
        image = _page_image(str(file.resolve()), info.st_mtime_ns, info.st_size, page - 1)
        markup = ('<div class="pdf-page-stage"><img draggable="false" alt="PDF 页面预览" '
                  'style="width:' + str(zoom) + '%;max-width:none;height:auto" src="data:image/png;base64,' + image + '"></div>')
        return markup, page, f"第 {page} / {total} 页"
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
