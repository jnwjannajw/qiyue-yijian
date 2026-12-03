"""Desktop-only bootstrap. The original CLI and web entry points are unchanged."""
import argparse
import json
import logging
import os
from pathlib import Path
import shutil
import socket
import sys
import threading

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT / "app"), str(ROOT / "site-packages")]
os.environ["GRADIO_ANALYTICS_ENABLED"] = "False"
os.environ["DO_NOT_TRACK"] = "1"
os.environ["NO_PROXY"] = "127.0.0.1,localhost"
os.environ["no_proxy"] = "127.0.0.1,localhost"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--state", required=True)
    parser.add_argument("--data", required=True)
    args = parser.parse_args()
    data = Path(args.data)
    data.mkdir(parents=True, exist_ok=True)
    temporary = data / "temp"
    temporary.mkdir(parents=True, exist_ok=True)
    os.environ["TEMP"] = os.environ["TMP"] = os.environ["TMPDIR"] = str(temporary)
    import tempfile
    tempfile.tempdir = str(temporary)
    # Keep dependency-created caches inside the portable data directory too.
    profile = data / "profile"
    profile.mkdir(parents=True, exist_ok=True)
    os.environ["USERPROFILE"] = str(profile)
    os.environ["HOME"] = str(profile)
    os.environ["LOCALAPPDATA"] = str(profile / "AppData" / "Local")
    os.environ["APPDATA"] = str(profile / "AppData" / "Roaming")
    os.environ["XDG_CACHE_HOME"] = str(data / "dependency-cache")
    os.environ["HF_HOME"] = str(data / "dependency-cache" / "huggingface")
    os.environ["PDF2ZH_DATA_DIR"] = str(data)
    os.environ["PDF2ZH_WORK_DIR"] = str(data / "pdf2zh_files")
    os.environ["PDF2ZH_DESKTOP_SETTINGS"] = str(data / "desktop-settings.json")
    os.environ["GRADIO_TEMP_DIR"] = str(data / "temp")
    os.chdir(data)
    logging.basicConfig(level=logging.INFO)

    # Ship only public model/font/tokenizer assets; never copy translation databases.
    asset_cache = data / "assets"
    for source in (ROOT / "assets").rglob("*"):
        if source.is_file():
            target = asset_cache / source.relative_to(ROOT / "assets")
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.exists() or target.stat().st_size != source.stat().st_size:
                shutil.copy2(source, target)

    import babeldoc.const as const
    const.CACHE_FOLDER = asset_cache
    const.TIKTOKEN_CACHE_FOLDER = asset_cache / "tiktoken"
    const.TIKTOKEN_CACHE_FOLDER.mkdir(parents=True, exist_ok=True)
    os.environ["TIKTOKEN_CACHE_DIR"] = str(const.TIKTOKEN_CACHE_FOLDER)
    from pdf2zh.doclayout import ModelInstance, OnnxModel
    ModelInstance.value = OnnxModel.load_available()
    if not (data / "glossaries.json").exists():
        from pdf2zh.glossary import import_file, save
        for preset in sorted((ROOT / "术语表模板").glob("*.csv")):
            save(preset.stem, import_file(preset))
    from pdf2zh.task_history import recover_interrupted
    recover_interrupted()
    from pdf2zh.gui import demo
    from pdf2zh.workbench import publish_status
    publish_status("ready", "已就绪 · 可以开始翻译")

    # Bypass the web launcher: no external browser, LAN listener or public tunnel.
    for attempt in range(5):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        try:
            demo.launch(server_name="127.0.0.1", server_port=port,
                        inbrowser=False, share=False, prevent_thread_lock=True,
                        quiet=True, show_error=True, favicon_path=str(ROOT / "app" / "pdf2zh" / "skins" / "app-icon.png"))
            break
        except OSError:
            if attempt == 4:
                raise
    from pdf2zh.workbench import install_preview_routes
    install_preview_routes(demo.app)
    state = Path(args.state)
    temp = state.with_suffix(".tmp")
    temp.write_text(json.dumps({"port": port, "pid": os.getpid(), "storage": {
        "data": str(data), "temporary": tempfile.gettempdir(),
        "profile": str(Path.home()), "model_cache": str(const.CACHE_FOLDER),
        "local_app_data": os.environ["LOCALAPPDATA"]}}), encoding="utf-8")
    temp.replace(state)
    threading.Event().wait()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        logging.exception("Desktop backend failed")
        sys.exit(1)
