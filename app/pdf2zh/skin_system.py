"""Presentation-only skin registry. Translation code has no dependency on skins."""
import json
import re
from urllib.parse import quote
from pathlib import Path
from html import escape

ROOT = Path(__file__).with_name("skins")


def catalog():
    return json.loads((ROOT / "catalog.json").read_text(encoding="utf-8"))


def skin_css():
    css = (ROOT / "base.css").read_text(encoding="utf-8")
    css += (ROOT / "controls.css").read_text(encoding="utf-8")
    for skin in catalog():
        css += (ROOT / skin["css"]).read_text(encoding="utf-8")
    css += (ROOT / "layout.css").read_text(encoding="utf-8")
    def asset(match):
        path = (ROOT / match.group(1)).resolve()
        if path.parent != ROOT.resolve() or path.suffix != ".svg":
            raise ValueError("Invalid skin asset")
        return "data:image/svg+xml," + quote(path.read_text(encoding="utf-8"), safe="")
    css = re.sub(r"skin-asset:([A-Za-z0-9_.-]+)", asset, css)
    return css


def skin_script():
    return (ROOT / "controller.js").read_text(encoding="utf-8").replace(
        "/*CATALOG*/", json.dumps([s["id"] for s in catalog()]))


def skin_picker():
    options = "".join(f'<option value="{escape(s["id"])}">{escape(s["name"])}</option>' for s in catalog())
    return '<div class="skin-controls"><label for="app-skin-select">界面皮肤</label><select id="app-skin-select" aria-label="界面皮肤">' + options + '</select><span>可搭配浅色 / 暗色模式</span></div>'
