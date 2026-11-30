import asyncio
import cgi
import json
import os
import shutil
import uuid
from functools import wraps
from inspect import signature
from threading import Lock
from asyncio import CancelledError
from pathlib import Path
import typing as T

import gradio as gr
import requests
import tqdm
from string import Template
import logging

from pdf2zh import __version__
from pdf2zh.high_level import translate
from pdf2zh.doclayout import ModelInstance
from pdf2zh.config import ConfigManager
from pdf2zh.desktop_support import output_directory, service_error_message
from pdf2zh.workbench import render_preview, result_summary, save_results, load_results, publish_status
from pdf2zh.translator import (
    AnythingLLMTranslator,
    AzureOpenAITranslator,
    AzureTranslator,
    BaseTranslator,
    BingTranslator,
    DeepLTranslator,
    DeepLXTranslator,
    DifyTranslator,
    ArgosTranslator,
    GeminiTranslator,
    GoogleTranslator,
    ModelScopeTranslator,
    OllamaTranslator,
    OpenAITranslator,
    SiliconTranslator,
    TencentTranslator,
    XinferenceTranslator,
    ZhipuTranslator,
    GrokTranslator,
    GroqTranslator,
    DeepseekTranslator,
    OpenAIlikedTranslator,
    QwenMtTranslator,
)
from babeldoc.docvision.doclayout import OnnxModel
from babeldoc import __version__ as babeldoc_version

logger = logging.getLogger(__name__)
cancellation_event_map = {}
translation_lock = Lock()


def managed_translation(function):
    call_signature = signature(function)

    @wraps(function)
    def run(*args, **kwargs):
        state = call_signature.bind(*args, **kwargs).arguments.get("state", {})
        if not translation_lock.acquire(blocking=False):
            raise gr.Error("已有翻译任务正在运行，请先点击“停止”，再提交新任务。")
        publish_status("preparing", "正在准备翻译 · 请勿重复提交")
        try:
            result = function(*args, **kwargs)
            publish_status("completed", "翻译已完成 · 可切换预览并分别导出", 1)
            return result
        except CancelledError:
            publish_status("cancelled", "翻译已停止 · 可以重新开始")
            raise
        except Exception as exc:
            message = str(exc.message) if isinstance(exc, gr.Error) else service_error_message(exc)
            event = cancellation_event_map.get(state.get("session_id"))
            cancelled = event is not None and event.is_set()
            publish_status("cancelled" if cancelled else "failed", message)
            raise
        finally:
            session_id = state.get("session_id")
            event = cancellation_event_map.pop(session_id, None)
            if event is not None:
                event.set()
            state["session_id"] = None
            translation_lock.release()

    return run

BABELDOC_MODEL = OnnxModel.load_available()
# The following variables associate strings with translators
service_map: dict[str, BaseTranslator] = {
    "Google": GoogleTranslator,
    "Bing": BingTranslator,
    "DeepL": DeepLTranslator,
    "DeepLX": DeepLXTranslator,
    "Ollama": OllamaTranslator,
    "Xinference": XinferenceTranslator,
    "AzureOpenAI": AzureOpenAITranslator,
    "OpenAI": OpenAITranslator,
    "Zhipu": ZhipuTranslator,
    "ModelScope": ModelScopeTranslator,
    "Silicon": SiliconTranslator,
    "Gemini": GeminiTranslator,
    "Azure": AzureTranslator,
    "Tencent": TencentTranslator,
    "Dify": DifyTranslator,
    "AnythingLLM": AnythingLLMTranslator,
    "Argos Translate": ArgosTranslator,
    "Grok": GrokTranslator,
    "Groq": GroqTranslator,
    "DeepSeek": DeepseekTranslator,
    "OpenAI-liked": OpenAIlikedTranslator,
    "Ali Qwen-Translation": QwenMtTranslator,
}

# The following variables associate strings with specific languages
lang_map = {
    "Simplified Chinese": "zh",
    "Traditional Chinese": "zh-TW",
    "English": "en",
    "French": "fr",
    "German": "de",
    "Japanese": "ja",
    "Korean": "ko",
    "Russian": "ru",
    "Spanish": "es",
    "Italian": "it",
}

# The following variable associate strings with page ranges
page_map = {
    "All": None,
    "First": [0],
    "First 5 pages": list(range(0, 5)),
    "Others": None,
}

# Check if this is a public demo, which has resource limits
flag_demo = False

# Limit resources
if ConfigManager.get("PDF2ZH_DEMO"):
    flag_demo = True
    service_map = {
        "Google": GoogleTranslator,
    }
    page_map = {
        "First": [0],
        "First 20 pages": list(range(0, 20)),
    }
    client_key = ConfigManager.get("PDF2ZH_CLIENT_KEY")
    server_key = ConfigManager.get("PDF2ZH_SERVER_KEY")


# Limit Enabled Services
enabled_services: T.Optional[T.List[str]] = ConfigManager.get("ENABLED_SERVICES")
if isinstance(enabled_services, list):
    default_services = ["Google", "Bing"]
    enabled_services_names = [str(_).lower().strip() for _ in enabled_services]
    enabled_services = [
        k
        for k in service_map.keys()
        if str(k).lower().strip() in enabled_services_names
    ]
    if len(enabled_services) == 0:
        raise RuntimeError("No services available.")
    enabled_services = default_services + enabled_services
else:
    enabled_services = list(service_map.keys())


# Configure about Gradio show keys
hidden_gradio_details: bool = bool(ConfigManager.get("HIDDEN_GRADIO_DETAILS"))


# Public demo control
def verify_recaptcha(response):
    """
    This function verifies the reCAPTCHA response.
    """
    recaptcha_url = "https://www.google.com/recaptcha/api/siteverify"
    data = {"secret": server_key, "response": response}
    result = requests.post(recaptcha_url, data=data).json()
    return result.get("success")


def download_with_limit(url: str, save_path: str, size_limit: int) -> str:
    """
    This function downloads a file from a URL and saves it to a specified path.

    Inputs:
        - url: The URL to download the file from
        - save_path: The path to save the file to
        - size_limit: The maximum size of the file to download

    Returns:
        - The path of the downloaded file
    """
    chunk_size = 1024
    total_size = 0
    with requests.get(url, stream=True, timeout=10) as response:
        response.raise_for_status()
        content = response.headers.get("Content-Disposition")
        try:  # filename from header
            _, params = cgi.parse_header(content)
            filename = params["filename"]
        except Exception:  # filename from url
            filename = os.path.basename(url)
        filename = os.path.splitext(os.path.basename(filename))[0] + ".pdf"
        with open(save_path / filename, "wb") as file:
            for chunk in response.iter_content(chunk_size=chunk_size):
                total_size += len(chunk)
                if size_limit and total_size > size_limit:
                    raise gr.Error("Exceeds file size limit")
                file.write(chunk)
    return save_path / filename


def stop_translate_file(state: dict) -> None:
    """
    This function stops the translation process.

    Inputs:
        - state: The state of the translation process

    Returns:- None
    """
    session_id = state["session_id"]
    if session_id is None:
        return
    if session_id in cancellation_event_map:
        logger.info(f"Stopping translation for session {session_id}")
        cancellation_event_map[session_id].set()
        publish_status("stopping", "正在停止翻译 · 请稍候")


@managed_translation
def translate_file(
    file_type,
    file_input,
    link_input,
    service,
    lang_from,
    lang_to,
    page_range,
    page_input,
    prompt,
    threads,
    skip_subset_fonts,
    ignore_cache,
    vfont,
    use_babeldoc,
    recaptcha_response,
    state,
    progress=gr.Progress(),
    *envs,
):
    """
    This function translates a PDF file from one language to another.

    Inputs:
        - file_type: The type of file to translate
        - file_input: The file to translate
        - link_input: The link to the file to translate
        - service: The translation service to use
        - lang_from: The language to translate from
        - lang_to: The language to translate to
        - page_range: The range of pages to translate
        - page_input: The input for the page range
        - prompt: The custom prompt for the llm
        - threads: The number of threads to use
        - recaptcha_response: The reCAPTCHA response
        - state: The state of the translation process
        - progress: The progress bar
        - envs: The environment variables

    Returns:
        - The translated file
        - The translated file
        - The translated file
        - The progress bar
        - The progress bar
        - The progress bar
    """
    session_id = uuid.uuid4()
    state["session_id"] = session_id
    cancellation_event_map[session_id] = asyncio.Event()
    # Translate PDF content using selected service.
    if flag_demo and not verify_recaptcha(recaptcha_response):
        raise gr.Error("reCAPTCHA fail")

    progress(0, desc="正在准备文档…")

    try:
        output = output_directory()
        output.mkdir(parents=True, exist_ok=True)
        probe = output / f".pdf2zh-write-{uuid.uuid4().hex}"
        probe.touch()
        probe.unlink()
    except (OSError, ValueError) as exc:
        raise gr.Error("输出文件夹不可用，请重新选择有写入权限的文件夹。") from exc

    if file_type == "File":
        if not file_input:
            raise gr.Error("请先添加 PDF 文档")
        target = output / Path(file_input).name
        file_path = str(target) if Path(file_input).resolve() == target.resolve() else shutil.copy(file_input, output)
    else:
        if not link_input:
            raise gr.Error("请填写 PDF 下载链接")
        file_path = download_with_limit(
            link_input,
            output,
            5 * 1024 * 1024 if flag_demo else None,
        )

    filename = os.path.splitext(os.path.basename(file_path))[0]
    file_raw = output / f"{filename}.pdf"
    file_mono = output / f"{filename}-mono.pdf"
    file_dual = output / f"{filename}-dual.pdf"

    translator = service_map[service]
    if page_range != "Others":
        selected_page = page_map[page_range]
    else:
        selected_page = []
        for p in page_input.split(","):
            if "-" in p:
                start, end = p.split("-")
                selected_page.extend(range(int(start) - 1, int(end)))
            else:
                selected_page.append(int(p) - 1)
    lang_from = lang_map[lang_from]
    lang_to = lang_map[lang_to]

    _envs = {}
    for i, env in enumerate(translator.envs.items()):
        _envs[env[0]] = envs[i]
    for k, v in _envs.items():
        if str(k).upper().endswith("API_KEY") and str(v) == "***":
            # Load Real API_KEYs from local configure file
            real_keys: str = ConfigManager.get_env_by_translatername(
                translator, k, None
            )
            _envs[k] = real_keys

    print(f"Files before translation: {os.listdir(output)}")

    def progress_bar(t: tqdm.tqdm):
        desc = getattr(t, "desc", "正在翻译，请稍候…")
        if desc == "":
            desc = "正在翻译，请稍候…"
        progress(t.n / t.total, desc=desc)
        publish_status("running", desc, t.n / t.total, force=False)

    try:
        count = float(threads)
        if not count.is_integer() or not 1 <= count <= 16:
            raise ValueError
        threads = int(count)
    except (ValueError, TypeError, OverflowError):
        raise gr.Error("并发请求数必须是 1–16 之间的整数。") from None

    param = {
        "files": [str(file_raw)],
        "pages": selected_page,
        "lang_in": lang_from,
        "lang_out": lang_to,
        "service": f"{translator.name}",
        "output": output,
        "thread": int(threads),
        "callback": progress_bar,
        "cancellation_event": cancellation_event_map[session_id],
        "envs": _envs,
        "prompt": Template(prompt) if prompt else None,
        "skip_subset_fonts": skip_subset_fonts,
        "ignore_cache": ignore_cache,
        "vfont": vfont,  # 添加自定义公式字体正则表达式
        "model": ModelInstance.value,
    }

    try:
        if use_babeldoc:
            return babeldoc_translate_file(**param)
        translate(**param)
    except CancelledError:
        raise gr.Error("翻译已停止")
    except Exception as exc:
        logger.error("Translation failed: %s", type(exc).__name__)
        raise gr.Error(service_error_message(exc)) from None
    print(f"Files after translation: {os.listdir(output)}")

    if not file_mono.exists() or not file_dual.exists():
        raise gr.Error("No output")

    progress(1.0, desc="翻译完成，可以查看或下载译文")
    allow_generated_files(file_mono, file_dual)

    return export_result(file_mono, file_dual, lang_to, file_raw)


def export_result(file_mono, file_dual, target_language="zh", source=None):
    chinese = target_language.lower().startswith("zh")
    allow_generated_files(file_mono, file_dual)
    if source is None:
        candidate = Path(file_mono).with_name(Path(file_mono).name.removesuffix("-mono.pdf") + ".pdf")
        source = candidate if candidate.is_file() else None
    documents = {"mono": str(Path(file_mono).resolve()), "dual": str(Path(file_dual).resolve())}
    if source:
        documents["source"] = str(Path(source).resolve())
    save_results(documents)
    markup, page, page_info = render_preview(documents, "mono")
    return (
        gr.update(value=str(file_mono), interactive=True,
                  label="导出中文版 PDF" if chinese else "导出译文版 PDF"),
        markup,
        gr.update(value=str(file_dual), interactive=True,
                  label="导出中英双语 PDF" if chinese else "导出双语对照 PDF"),
        gr.update(value=result_summary(documents)),
        documents,
        gr.update(value="mono"),
        gr.update(value=page),
        page_info,
    )


def upload_preview(file):
    documents = {"source": str(Path(file).resolve())} if file else {}
    save_results(documents)
    markup, page, info = render_preview(documents, "source")
    return (markup, gr.update(value=None, interactive=False, label="导出中文版 PDF"),
            gr.update(value=None, interactive=False, label="导出中英双语 PDF"),
            gr.update(value='<div class="export-result-heading">导出结果</div><p class="card-caption">翻译完成后，两种结果将分别显示在这里。</p>'),
            documents, gr.update(value="source"), gr.update(value=page), info)


def turn_preview(documents, kind, page, zoom, offset):
    return render_preview(documents, kind, int(page or 1) + offset, zoom)


def restore_exports():
    # Keep already-generated documents available after a desktop preview restart.
    previous = load_results()
    if previous.get("mono") and previous.get("dual"):
        return export_result(previous["mono"], previous["dual"], "", previous.get("source"))
    folders = {output_directory()}
    if os.environ.get("PDF2ZH_DATA_DIR"):
        folders.add(Path(os.environ["PDF2ZH_DATA_DIR"]) / "pdf2zh_files")
    # Older previews saved artifacts in the former global output folder.
    settings = os.environ.get("PDF2ZH_DESKTOP_SETTINGS")
    if settings:
        try:
            legacy = json.loads(Path(settings).read_text(encoding="utf-8-sig")).get("output_directory")
            if legacy and Path(legacy).is_absolute():
                folders.add(Path(legacy))
        except (OSError, ValueError):
            pass
    candidates = [path for folder in folders for path in folder.glob("*-mono.pdf")]
    for mono in sorted(candidates, key=lambda p: p.stat().st_mtime, reverse=True):
        dual = mono.with_name(mono.name[:-len("-mono.pdf")] + "-dual.pdf")
        if dual.is_file():
            return export_result(mono, dual, "")
    return tuple(gr.skip() for _ in range(8))


def allow_generated_files(*paths):
    # Permit only generated PDFs, not the entire user-selected folder.
    for path in paths:
        if path:
            absolute = str(Path(path).resolve())
            if absolute not in demo.allowed_paths:
                demo.allowed_paths.append(absolute)


def babeldoc_translate_file(**kwargs):
    from babeldoc.high_level import init as babeldoc_init

    babeldoc_init()
    from babeldoc.high_level import async_translate as babeldoc_translate
    from babeldoc.translation_config import TranslationConfig as YadtConfig

    for translator in [
        GoogleTranslator,
        BingTranslator,
        DeepLTranslator,
        DeepLXTranslator,
        OllamaTranslator,
        XinferenceTranslator,
        AzureOpenAITranslator,
        OpenAITranslator,
        ZhipuTranslator,
        ModelScopeTranslator,
        SiliconTranslator,
        GeminiTranslator,
        AzureTranslator,
        TencentTranslator,
        DifyTranslator,
        AnythingLLMTranslator,
        ArgosTranslator,
        GrokTranslator,
        GroqTranslator,
        DeepseekTranslator,
        OpenAIlikedTranslator,
        QwenMtTranslator,
    ]:
        if kwargs["service"] == translator.name:
            translator = translator(
                kwargs["lang_in"],
                kwargs["lang_out"],
                "",
                envs=kwargs["envs"],
                prompt=kwargs["prompt"],
                ignore_cache=kwargs["ignore_cache"],
            )
            break
    else:
        raise ValueError("Unsupported translation service")
    import asyncio
    from babeldoc.main import create_progress_handler

    for file in kwargs["files"]:
        file = file.strip("\"'")
        yadt_config = YadtConfig(
            input_file=file,
            font=None,
            pages=",".join((str(x) for x in getattr(kwargs, "raw_pages", []))),
            output_dir=kwargs["output"],
            doc_layout_model=BABELDOC_MODEL,
            translator=translator,
            debug=False,
            lang_in=kwargs["lang_in"],
            lang_out=kwargs["lang_out"],
            no_dual=False,
            no_mono=False,
            qps=kwargs["thread"],
            use_rich_pbar=False,
            disable_rich_text_translate=not isinstance(translator, OpenAITranslator),
            skip_clean=kwargs["skip_subset_fonts"],
            report_interval=0.5,
        )

        async def yadt_translate_coro(yadt_config):
            progress_context, progress_handler = create_progress_handler(yadt_config)

            # 开始翻译
            with progress_context:
                async for event in babeldoc_translate(yadt_config):
                    progress_handler(event)
                    if yadt_config.debug:
                        logger.debug(event)
                    kwargs["callback"](progress_context)
                    if kwargs["cancellation_event"].is_set():
                        yadt_config.cancel_translation()
                        raise CancelledError
                    if event["type"] == "finish":
                        result = event["translate_result"]
                        logger.info("Translation Result:")
                        logger.info(f"  Original PDF: {result.original_pdf_path}")
                        logger.info(f"  Time Cost: {result.total_seconds:.2f}s")
                        logger.info(f"  Mono PDF: {result.mono_pdf_path or 'None'}")
                        logger.info(f"  Dual PDF: {result.dual_pdf_path or 'None'}")
                        file_mono = result.mono_pdf_path
                        file_dual = result.dual_pdf_path
                        break
            import gc

            gc.collect()
            allow_generated_files(file_mono, file_dual)
            return export_result(file_mono, file_dual, kwargs["lang_out"], file)

        return asyncio.run(yadt_translate_coro(yadt_config))


# Global setup
custom_blue = gr.themes.Color(
    c50="#E8F3FF",
    c100="#BEDAFF",
    c200="#94BFFF",
    c300="#6AA1FF",
    c400="#4080FF",
    c500="#165DFF",  # Primary color
    c600="#0E42D2",
    c700="#0A2BA6",
    c800="#061D79",
    c900="#03114D",
    c950="#020B33",
)

custom_css = """
    :root {
        color-scheme:light;
        --app-bg:#f4f6fb; --app-surface:#ffffff; --app-surface2:#f4f6fa; --app-input:#f8fafc;
        --app-title:#17243e; --app-text:#243450; --app-muted:#64748b; --app-subtle:#7a879b;
        --app-border:#e3e8f1; --app-accent:#2563eb; --app-accent-soft:#edf3ff; --app-accent-hover:#dfeaff; --app-accent-border:#dbe7ff;
        --app-success:#168868; --app-success-soft:#eef9f5; --app-success-border:#d4eee4;
        --app-error:#b4533c; --app-error-soft:#fff3ef; --app-preview:#e9edf4; --app-primary:#2563eb;
    }
    :root[data-app-theme="dark"] {
        color-scheme:dark !important;
        --app-bg:#0c1321; --app-surface:#131e30; --app-surface2:#1a283d; --app-input:#172337;
        --app-title:#edf3ff; --app-text:#dbe5f5; --app-muted:#a5b4cd; --app-subtle:#99aac3;
        --app-border:#2b3950; --app-accent:#8bbaff; --app-accent-soft:#172f51; --app-accent-hover:#203d63; --app-accent-border:#2f5180;
        --app-success:#7be5b9; --app-success-soft:#11382c; --app-success-border:#225940;
        --app-error:#ffb29c; --app-error-soft:#3e2529; --app-preview:#080f1c; --app-primary:#2563eb;
    }
    :root[data-app-theme="dark"] .workspace-card { box-shadow:0 6px 24px #00000024; }
    .brand-mark, :root #translate-action { background:var(--app-primary) !important; }
    .pdf-page-stage img { background:#ffffff !important; }
    #translate-action:disabled { opacity:.55; }

    body { background: var(--app-bg) !important; }
    .gradio-container {
        width:100% !important; max-width: 1540px !important; margin: 0 auto !important;
        padding: 24px 30px 20px !important; background: var(--app-bg) !important;
        font-family: 'Microsoft YaHei UI', 'Segoe UI', sans-serif !important;
    }
    footer { display: none !important; }
    .hero { display:flex; align-items:center; justify-content:space-between; gap:16px; margin:0 0 22px; }
    .hero-brand { display:flex; align-items:center; gap:14px; }
    .brand-mark { width:46px; height:46px; display:grid; place-items:center; background:var(--app-accent); border-radius:14px; box-shadow:0 6px 16px #2563eb22; }
    .hero h1 { font-size:24px; line-height:1.4; letter-spacing:-.5px; color:var(--app-title); margin:0; font-weight:700; }
    .hero p { font-size:12px; color:var(--app-subtle); margin:4px 0 0; }
    .hero-badge { padding:7px 12px; background:var(--app-accent-soft); color:var(--app-accent); border:1px solid var(--app-accent-border); border-radius:20px; font-size:11px; white-space:nowrap; }
    #workspace { display:grid !important; grid-template-columns:minmax(330px, 5fr) minmax(450px, 8fr); gap:22px !important; align-items:start !important; }
    .workspace-card { background:var(--app-surface) !important; border:1px solid var(--app-border) !important; border-radius:18px !important; padding:22px !important; box-shadow:0 4px 20px #263d6305; gap:12px !important; }
    .section-heading { display:flex; align-items:center; gap:9px; margin:0 0 3px; font-size:15px; font-weight:700; color:var(--app-text); }
    .step-number { display:inline-grid; place-items:center; width:23px; height:23px; font-size:11px; color:var(--app-accent); background:var(--app-accent-soft); border-radius:7px; }
    .section-divider { height:1px; background:var(--app-border); margin:6px 0; }
    .card-caption { font-size:12px; color:var(--app-subtle); margin:0; line-height:1.7; }
    .workspace-card .block { border-color:var(--app-border) !important; box-shadow:none !important; }
    .workspace-card .form { border:0 !important; background:transparent !important; padding:0 !important; gap:10px !important; }
    #settings-scroll { max-height:calc(100vh - 310px); overflow-y:auto; overflow-x:hidden; scrollbar-width:thin; padding-right:6px; gap:10px !important; min-width:0 !important; }
    #settings-scroll > * { flex-shrink:0 !important; }
    .workspace-card label > span, .workspace-card .block-label { color:var(--app-muted) !important; font-size:12px !important; }
    .workspace-card input, .workspace-card textarea { font-size:13px !important; }
    .input-file { border:1.5px dashed var(--app-accent-border) !important; border-radius:12px !important; background:var(--app-input) !important; min-height:125px !important; }
    .input-file .wrap { min-height:100px !important; }
    .input-file:hover { border-color:var(--app-accent) !important; background:var(--app-accent-soft) !important; }
    #source-type { border:0 !important; background:transparent !important; padding:0 !important; }
    #source-type .wrap { gap:8px !important; }
    #page-selection { border:0 !important; background:transparent !important; }
    #page-selection label { border-radius:7px !important; font-size:12px !important; }
    #advanced-tools { display:grid !important; grid-template-columns:minmax(0,1fr) auto; grid-template-rows:auto auto; gap:0 !important; background:var(--app-input) !important; border:1px solid var(--app-border) !important; border-radius:10px !important; }
    #advanced-settings { display:contents !important; }
    #advanced-settings > button { grid-column:1; grid-row:1; display:flex; align-items:center; min-height:44px; margin:0 !important; padding:8px 12px !important; }
    #advanced-settings > div { grid-column:1 / -1; grid-row:2; min-width:0; padding:0 12px 12px; }
    #usage-guide-trigger { grid-column:2; grid-row:1; align-self:center; justify-self:end; width:auto !important; min-width:0 !important; min-height:0 !important; padding:0 !important; margin:0 12px 0 0 !important; border:0 !important; background:transparent !important; }
    #usage-guide-trigger > div { padding:0 !important; }
    #usage-guide-trigger button { background:var(--app-accent-soft); color:var(--app-accent); border:1px solid var(--app-accent-border); border-radius:6px; font-size:12px; padding:4px 9px; cursor:pointer; }
    #usage-guide-trigger button:hover { background:var(--app-accent-hover); }
    #usage-guide-layer { height:0 !important; min-height:0 !important; padding:0 !important; margin:0 !important; border:0 !important; overflow:visible !important; }
    #usage-guide-dialog { position:fixed; inset:0; margin:auto; width:min(720px, calc(100vw - 36px)); max-height:84vh; border:1px solid var(--app-border); border-radius:18px; padding:0; background:var(--app-surface); color:var(--app-text); box-shadow:0 24px 80px #12284d33; }
    #usage-guide-dialog::backdrop { background:#17243e66; backdrop-filter:blur(3px); }
    .usage-guide-header { display:flex; align-items:center; justify-content:space-between; padding:18px 24px; border-bottom:1px solid var(--app-border); }
    .usage-guide-header h2 { margin:0; font-size:20px; font-weight:700; color:var(--app-title); }
    .usage-guide-header button { padding:6px 12px; border-radius:7px; background:var(--app-surface2); color:var(--app-muted); cursor:pointer; font-size:12px; }
    .usage-guide-body { max-height:calc(84vh - 76px); overflow-y:auto; padding:20px 26px 26px; font-size:13px; line-height:1.85; }
    .usage-guide-body h3 { font-size:15px; font-weight:700; color:var(--app-text); margin:20px 0 8px; }
    .usage-guide-body h3:first-child { margin-top:0; }
    .usage-guide-body p { margin:0 0 9px; }
    .usage-guide-body ol, .usage-guide-body ul { padding-left:22px; margin:0 0 12px; list-style:revert; }
    .usage-guide-body li { margin-bottom:6px; }
    .usage-guide-body dt { font-weight:600; color:var(--app-text); margin-top:10px; }
    .usage-guide-body dd { margin:2px 0 8px; color:var(--app-muted); }
    .usage-guide-tip { border:1px solid var(--app-accent-border); background:var(--app-accent-soft); border-radius:9px; padding:10px 13px; color:var(--app-accent); }
    .pdf-page-stage { height:100%; width:100%; overflow:auto; background:var(--app-preview); padding:12px; box-sizing:border-box; }
    .pdf-page-stage img { display:block; margin:0 auto; background:var(--app-surface); box-shadow:0 2px 12px #263d6320; }
    .preview-empty { height:100%; min-height:160px; display:flex; flex-direction:column; align-items:center; justify-content:center; color:var(--app-subtle); background:var(--app-surface2); font-size:12px; }
    .preview-empty span { border:1px solid var(--app-border); border-radius:8px; padding:12px; margin-bottom:10px; font-weight:600; }
    #preview-toolbar { align-items:center; gap:10px !important; flex-shrink:0; }
    #preview-fullscreen { min-width:95px !important; padding:0 !important; border:0 !important; background:transparent !important; }
    #preview-fullscreen button { border:1px solid var(--app-border); border-radius:7px; background:var(--app-input); color:var(--app-muted); padding:7px 10px; font-size:12px; cursor:pointer; }
    #preview-controls { align-items:center; gap:8px !important; flex-shrink:0; }
    #preview-controls button { height:32px !important; min-height:32px !important; }
    #preview-controls p { font-size:11px; color:var(--app-subtle); white-space:nowrap; }
    #document-preview { min-height:160px !important; padding:0 !important; flex:1 1 0 !important; }
    #document-preview > div, #document-preview .html-container { height:100%; padding:0 !important; }
    #export-panel { gap:8px !important; flex:0 0 auto !important; height:auto !important; flex-wrap:nowrap !important; }
    #preview-card { flex-wrap:nowrap !important; }
    .workspace-card .html-container { padding:0 !important; }
    #preview-controls .block { padding:0 !important; }
    #export-details { padding:0 !important; background:transparent !important; border:0 !important; }
    .export-result-heading { color:var(--app-text); font-size:14px; font-weight:700; margin:0 0 6px; }
    .result-meta-grid { display:grid; grid-template-columns:minmax(0,1fr) minmax(0,1fr); gap:10px; }
    .result-meta { min-width:0; border-bottom:1px solid var(--app-border); padding-bottom:6px; }
    .result-meta strong { font-size:11px; color:var(--app-muted); }
    .result-name { font-size:11px; color:var(--app-muted); white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
    .result-meta small { font-size:10px; color:var(--app-subtle); }
    .result-links { display:flex; gap:10px; margin-top:3px; }
    .result-links button { font-size:10px; color:var(--app-accent); background:none; border:0; padding:0; cursor:pointer; }
    #task-status-chip { padding:8px 10px; border-radius:8px; font-size:11px; color:var(--app-muted); background:var(--app-surface2); }
    #task-status-chip[data-state="running"], #task-status-chip[data-state="preparing"] { color:var(--app-accent); background:var(--app-accent-soft); }
    #task-status-chip[data-state="failed"] { color:var(--app-error); background:var(--app-error-soft); }
    #task-status-chip[data-state="completed"] { color:var(--app-success); background:var(--app-success-soft); }
    #preview-card.preview-expanded { position:fixed !important; inset:12px; z-index:1000; height:calc(100vh - 24px) !important; border-radius:14px; }
    #preview-card.preview-expanded #export-panel { display:none !important; }
    @media(min-width:1001px) and (min-height:700px) {
        body { overflow:hidden !important; }
        .gradio-container { padding:14px 22px 8px !important; height:100vh; overflow:hidden !important; }
        .hero { margin-bottom:8px; }
        .hero h1 { font-size:22px; }
        #workspace { height:calc(100vh - 106px); min-height:0; }
        #workspace > .workspace-card { height:100%; min-height:0 !important; padding:16px !important; gap:8px !important; }
        #settings-scroll { flex:1 1 0 !important; max-height:none !important; min-height:0; }
        #preview-card { position:relative !important; top:0 !important; min-height:0 !important; }
        #preview-toolbar .wrap { gap:6px; }
        #export-directories { padding:0 !important; background:transparent !important; }
        .export-destination { padding:8px 10px; }
        .export-destination label { margin-bottom:5px; font-size:11px; }
        #export-actions button, #export-actions a { min-height:36px !important; }
    }
    @media(max-width:1000px) { #document-preview { height:440px !important; flex:none !important; } }
    @media(max-height:699px) {
        body { overflow:auto !important; }
        .gradio-container { height:auto !important; overflow:visible !important; }
        #workspace { height:auto; }
        #settings-scroll { max-height:none; overflow:visible; }
        #preview-card { position:static !important; height:auto !important; min-height:0 !important; }
        #document-preview { height:440px !important; flex:none !important; }
    }
    #actions { gap:10px !important; margin-top:6px; padding-top:12px; border-top:1px solid var(--app-border); }
    #translate-action { min-height:44px !important; border:0 !important; border-radius:10px !important; background:var(--app-primary) !important; color:white !important; font-size:14px !important; font-weight:600 !important; box-shadow:0 4px 10px #2563eb20 !important; }
    #translate-action:hover { background:#1d4ed8 !important; }
    #cancel-action { min-height:44px !important; border-radius:10px !important; background:var(--app-surface2) !important; border:1px solid var(--app-border) !important; color:var(--app-muted) !important; }
    #preview-card { position:sticky; top:20px; align-self:flex-start; min-height:calc(100vh - 158px); }
    #document-preview { border:1px solid var(--app-border) !important; border-radius:12px !important; overflow:hidden; background:var(--app-input) !important; }
    #document-preview .pdf-canvas { background:var(--app-preview) !important; }
    #export-actions { gap:12px !important; }
    #export-actions button, #export-actions a { min-height:46px; border-radius:10px !important; font-size:13px !important; font-weight:600 !important; }
    #export-mono { background:var(--app-accent-soft) !important; color:var(--app-accent) !important; border:1px solid var(--app-accent-border) !important; }
    #export-dual { background:var(--app-success-soft) !important; color:var(--app-success) !important; border:1px solid var(--app-success-border) !important; }
    .export-destinations { display:grid; grid-template-columns:minmax(0,1fr) minmax(0,1fr); gap:12px; }
    .export-destination { min-width:0; border:1px solid var(--app-border); background:var(--app-input); border-radius:11px; padding:13px; }
    .export-destination label { display:block; font-size:12px; font-weight:600; color:var(--app-muted); margin-bottom:8px; }
    .export-path-row { display:flex; align-items:center; gap:8px; }
    .export-path-row input { min-width:0; flex:1; border:0; background:transparent; color:var(--app-muted); font-size:12px; text-overflow:ellipsis; padding:0; outline:none; }
    .export-path-row button { flex-shrink:0; border:1px solid var(--app-border); border-radius:7px; padding:6px 9px; font-size:11px; background:var(--app-surface); color:var(--app-accent); cursor:pointer; }
    .export-path-row button:hover { background:var(--app-accent-soft); }
    @media(max-width:700px) { .export-destinations { grid-template-columns:1fr; } }
    .pdf-canvas canvas { max-width:100%; }
    .secondary-text { color:var(--app-subtle) !important; font-size:11px !important; line-height:1.7 !important; }
    .secondary-text a { color:var(--app-subtle) !important; text-decoration:none !important; }
    .progress-bar-wrap, .progress-bar { border-radius:8px !important; }
    .env-warning { color:#b76a15 !important; }
    .env-success { color:var(--app-success) !important; }
    @media(max-width:1000px) {
        .gradio-container { padding:18px !important; }
        .workspace-card { padding:18px !important; }
        #workspace { gap:16px !important; grid-template-columns:minmax(0, 1fr); }
        #preview-card { position:static; }
        #settings-scroll { max-height:none; overflow:visible; }
        .hero-badge { display:none; }
    }
"""

desktop_export_js = r"""() => {
    const applyTheme = value => {
        const theme = value === 'dark' ? 'dark' : 'light';
        document.documentElement.dataset.appTheme = theme;
        document.documentElement.classList.toggle('dark', theme === 'dark');
        document.body.classList.toggle('dark', theme === 'dark');
        try { localStorage.setItem('pdf2zh-theme', theme); } catch (_) {}
    };
    window.__pdf2zhApplyTheme = applyTheme;
    let savedTheme = window.__pdf2zhInitialTheme;
    if (!savedTheme) { try { savedTheme = localStorage.getItem('pdf2zh-theme'); } catch (_) {} }
    applyTheme(savedTheme || 'light');
    if (!window.__pdf2zhFitWorkbench) {
        const fit = () => {
            const panel = document.getElementById('workspace');
            if (!panel) return;
            const height = innerWidth > 1000 && innerHeight >= 700 ? Math.max(0, innerHeight - panel.getBoundingClientRect().top - 12) + 'px' : '';
            if (panel.style.height !== height) panel.style.height = height;
        };
        window.__pdf2zhFitWorkbench = fit;
        window.addEventListener('resize', fit);
        new ResizeObserver(fit).observe(document.documentElement);
        setTimeout(fit, 0); setTimeout(fit, 400);
    }
    if (!window.__pdf2zhPreviewTools) {
        window.__pdf2zhPreviewTools = true;
        document.addEventListener('click', event => {
            if (!event.target.closest('[data-preview-fullscreen]')) return;
            const panel = document.getElementById('preview-card');
            if (!panel) return;
            const expanded = panel.classList.toggle('preview-expanded');
            event.target.closest('button').textContent = expanded ? '退出放大 ⛶' : '放大预览 ⛶';
        });
        document.addEventListener('keydown', event => {
            if (event.key !== 'Escape') return;
            const panel = document.getElementById('preview-card');
            if (panel) panel.classList.remove('preview-expanded');
            const button = document.querySelector('[data-preview-fullscreen]');
            if (button) button.textContent = '放大预览 ⛶';
        });
    }
    if (!window.__pdf2zhUsageGuide) {
        window.__pdf2zhUsageGuide = true;
        document.addEventListener('click', event => {
            const dialog = document.getElementById('usage-guide-dialog');
            if (!dialog) return;
            if (event.target.closest('[data-open-usage-guide]')) {
                if (!dialog.open) dialog.showModal();
            } else if (event.target.closest('[data-close-usage-guide]')) {
                dialog.close();
            } else if (event.target === dialog) {
                const box = dialog.getBoundingClientRect();
                if (event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom) dialog.close();
            }
        });
    }
    const host = window.chrome && window.chrome.webview;
    if (!host) return;
    if (window.__pdf2zhExportBridge) {
        host.postMessage({action:'get_export_directories'});
        return;
    }
    window.__pdf2zhExportBridge = true;
    let paths = {};
    let task = {state:'ready',message:'已就绪 · 可以开始翻译'};
    const renderStatus = () => {
        const busy = ['preparing','running','stopping'].includes(task.state);
        const start = document.getElementById('translate-action');
        const stop = document.getElementById('cancel-action');
        const chip = document.getElementById('task-status-chip');
        if (start) { const b = start.matches('button') ? start : start.querySelector('button'); if(b) b.disabled = busy; }
        if (stop) { const b = stop.matches('button') ? stop : stop.querySelector('button'); if(b) b.disabled = !busy; }
        if (chip) {
            if (chip.textContent !== task.message) chip.textContent = task.message;
            if (chip.dataset.state !== task.state) chip.dataset.state = task.state;
        }
    };
    const renderPaths = () => {
        for (const kind of ['mono','dual']) {
            const field = document.getElementById('export-path-' + kind);
            if (field) {
                const value = paths[kind] || '';
                if (field.value !== value) field.value = value;
                if (field.title !== value) field.title = value;
            }
        }
        renderStatus();
    };
    host.addEventListener('message', event => {
        if (event.data && event.data.action === 'runtime_status') {
            task = event.data;
            renderStatus();
        }
        if (event.data && event.data.action === 'export_directories') {
            paths = event.data;
            renderPaths();
        }
    });
    document.addEventListener('click', event => {
        const open = event.target.closest('[data-result-open]');
        const folder = event.target.closest('[data-result-folder]');
        if (open || folder) {
            host.postMessage({action:open ? 'open_result' : 'open_result_folder',kind:open ? open.dataset.resultOpen : folder.dataset.resultFolder});
            return;
        }
        const button = event.target.closest('[data-export-directory]');
        if (!button) return;
        event.preventDefault();
        host.postMessage({action:'choose_export_directory',kind:button.dataset.exportDirectory});
    });
    new MutationObserver(renderPaths).observe(document.body,{childList:true,subtree:true});
    host.postMessage({action:'get_export_directories'});
}"""

usage_guide_html = '''<dialog id="usage-guide-dialog" aria-labelledby="usage-guide-title">
  <div class="usage-guide-header"><h2 id="usage-guide-title">使用指南</h2>
    <button type="button" data-close-usage-guide aria-label="关闭使用指南">关闭 ×</button></div>
  <div class="usage-guide-body">
    <h3>快速开始</h3>
    <ol><li>添加本地 PDF，或通过可直接下载 PDF 的链接导入。</li>
      <li>选择翻译服务；使用 DeepSeek 等 API 服务时，填写该服务的 API 密钥和模型名称。</li>
      <li>设置原文语言、译文语言和页码。首次使用建议选择“仅首页”，确认服务和排版效果。</li>
      <li>在右侧导出区，提前分别设置译文版与双语版的存储文件夹。</li>
      <li>点击“开始翻译”，根据页数与段落进度查看状态；完成后预览译文并分别导出。</li></ol>
    <h3>明暗主题</h3>
    <p>点击窗口上方的“暗色模式”或“浅色模式”即可切换。选择会自动记住，切换时无需刷新，也不会中断当前翻译。</p>
    <h3>高级设置怎么选</h3>
    <dl><dt>并发请求数</dt><dd>同时发送的翻译请求数量，默认为 4。出现限流或网络不稳定时，可先降为 1–2；提高数量不一定更快。</dd>
      <dt>跳过字体精简</dt><dd>省略导出前的字体精简步骤，可能缩短处理时间，但生成的 PDF 通常更大。一般保持不勾选。</dd>
      <dt>忽略翻译缓存</dt><dd>重新请求翻译，不复用已有译文。适合更换服务或希望重新翻译时使用，可能增加耗时和 API 用量。</dd>
      <dt>公式字体规则（正则表达式）</dt><dd>指定哪些字体应按公式保留。留空使用默认识别；不熟悉正则表达式时保持空白即可。</dd>
      <dt>使用 BabelDOC 排版引擎</dt><dd>切换到另一种排版流程。遇到复杂页面或文字重叠时可尝试，先试译首页，对比实际效果。</dd>
      <dt>自定义翻译提示词</dt><dd>部分 AI 服务会显示该选项，可填写术语、语气等翻译要求。一般使用默认提示词即可。</dd></dl>
    <h3>导出与存储</h3>
    <ul><li>译文版 PDF 以译文为主；双语版 PDF 同时保留原文与译文，两个文件可以独立保存。</li>
      <li>两个存储位置会分别记住。已设置位置时，点击导出直接保存；同名文件自动编号。</li>
      <li>未设置位置时，导出会弹出“另存为”。取消导出不会删除应用中已完成的翻译结果。</li></ul>
    <h3>常见问题</h3>
    <dl><dt>进度暂时不动</dt><dd>先查看当前页数和已完成段落数。默认翻译流程连续 90 秒没有段落完成时会自动停止；也可以点击“停止”后再换服务或降低并发数。</dd>
      <dt>请求受限（429）</dt><dd>降低并发数，稍后重试或更换翻译服务。Google 网页翻译也可能限制当前网络的请求。</dd>
      <dt>密钥验证失败（401）或余额不足（402）</dt><dd>401 请检查密钥是否有效；402 请检查 API 服务账户余额。软件会清理密钥首尾空白，密钥内容请勿分享。</dd>
      <dt>连接失败或超时</dt><dd>检查网络、代理和服务地址。网页翻译的连接等待为 5 秒、读取等待为 20 秒；DeepSeek 等兼容 API 的单次请求超时为 60 秒。</dd>
      <dt>译文出现文字重叠或公式错位</dt><dd>保留原文件，先试用另一排版引擎。扫描件或特殊字体的 PDF 可能需要先进行文字识别或文件处理。</dd></dl>
    <p class="usage-guide-tip">运行日志可通过窗口上方的“运行日志”查看。遇到问题时，可提供错误提示和所用服务名称，避免发送 API 密钥。</p>
  </div></dialog>'''

demo_recaptcha = """
    <script src="https://www.google.com/recaptcha/api.js?render=explicit" async defer></script>
    <script type="text/javascript">
        var onVerify = function(token) {
            el=document.getElementById('verify').getElementsByTagName('textarea')[0];
            el.value=token;
            el.dispatchEvent(new Event('input'));
        };
    </script>
    """

tech_details_string = f"""
                    <summary>关于 PDF2ZH</summary>
                    - GitHub: <a href="https://github.com/Byaidu/PDFMathTranslate">Byaidu/PDFMathTranslate</a><br>
                    - BabelDOC: <a href="https://github.com/funstory-ai/BabelDOC">funstory-ai/BabelDOC</a><br>
                    - GUI by: <a href="https://github.com/reycn">Rongxin</a><br>
                    - pdf2zh Version: {__version__} <br>
                    - BabelDOC Version: {babeldoc_version}
                """


# The following code creates the GUI
with gr.Blocks(
    title="PDF2ZH · 论文翻译工作台",
    fill_width=True,
    theme=gr.themes.Default(
        primary_hue=custom_blue, spacing_size="sm", radius_size="lg",
    ).set(
        body_background_fill="#f4f6fb", body_background_fill_dark="#0c1321",
        body_text_color="#243450", body_text_color_dark="#dbe5f5",
        background_fill_primary="#ffffff", background_fill_primary_dark="#131e30",
        background_fill_secondary="#f8fafc", background_fill_secondary_dark="#1a283d",
        block_background_fill="#ffffff", block_background_fill_dark="#131e30",
        input_background_fill="#f8fafc", input_background_fill_dark="#172337",
        block_border_color="#e5eaf2", block_border_color_dark="#2b3950",
        input_border_color="#e5eaf2", input_border_color_dark="#2b3950",
        block_label_text_color="#64748b", block_label_text_color_dark="#a5b4cd",
        block_title_text_color="#334155", block_title_text_color_dark="#edf3ff",
        body_text_color_subdued="#7a879b", body_text_color_subdued_dark="#99aac3",
        button_secondary_background_fill_dark="#1a283d", button_secondary_text_color_dark="#dbe5f5",
        button_secondary_border_color_dark="#2b3950", input_placeholder_color_dark="#99aac3",

    ),
    css=custom_css,
    js=desktop_export_js,
    head=demo_recaptcha if flag_demo else "",
) as demo:
    gr.HTML('''<div class="hero"><div class="hero-brand">
      <div class="brand-mark"><svg width="27" height="27" viewBox="0 0 28 28" fill="none" aria-hidden="true"><path d="M7 3h10l5 5v17H7V3Z" stroke="white" stroke-width="1.8" stroke-linejoin="round"/><path d="M16 3v6h6M10 14h9M10 18h7" stroke="white" stroke-width="1.8" stroke-linecap="round"/></svg></div>
      <div><h1>论文翻译工作台</h1><p>读懂每一篇好论文，保留原文的公式与排版。</p></div></div>
      <span class="hero-badge">PDF2ZH &nbsp; / &nbsp; DESKTOP</span></div>''')

    gr.HTML(usage_guide_html, elem_id="usage-guide-layer")
    with gr.Row(elem_id="workspace"):
        with gr.Column(scale=5, min_width=330, elem_classes=["workspace-card"]):
            with gr.Column(elem_id="settings-scroll"):
                gr.HTML('<div class="section-heading"><span class="step-number">01</span> 添加文档</div>')
                file_type = gr.Radio(
                    choices=[("本地文件", "File"), ("链接导入", "Link")],
                    label="文档来源", show_label=False, elem_id="source-type",
                    value="File",
                )
                file_input = gr.File(
                    label="PDF 文档", show_label=False,
                    file_count="single",
                    file_types=[".pdf"],
                    type="filepath",
                    elem_classes=["input-file"],
                )
                link_input = gr.Textbox(
                    label="PDF 下载链接", placeholder="https://example.com/paper.pdf",
                    visible=False,
                    interactive=True,
                )
                gr.HTML('<div class="section-divider"></div><div class="section-heading"><span class="step-number">02</span> 翻译设置</div>')
                service = gr.Dropdown(
                    label="翻译服务",
                    choices=enabled_services,
                    value=enabled_services[0],
                )
                envs = []
                for i in range(3):
                    envs.append(
                        gr.Textbox(
                            visible=False,
                            interactive=True,
                        )
                    )
                with gr.Row():
                    lang_from = gr.Dropdown(
                        label="原文语言",
                        choices=[({"English":"英语", "Simplified Chinese":"简体中文", "Traditional Chinese":"繁体中文", "Japanese":"日语", "Korean":"韩语", "French":"法语", "German":"德语", "Spanish":"西班牙语", "Russian":"俄语"}.get(name,name),name) for name in lang_map],
                        value=ConfigManager.get("PDF2ZH_LANG_FROM", "English"),
                    )
                    lang_to = gr.Dropdown(
                        label="译文语言",
                        choices=[({"English":"英语", "Simplified Chinese":"简体中文", "Traditional Chinese":"繁体中文", "Japanese":"日语", "Korean":"韩语", "French":"法语", "German":"德语", "Spanish":"西班牙语", "Russian":"俄语"}.get(name,name),name) for name in lang_map],
                        value=ConfigManager.get("PDF2ZH_LANG_TO", "Simplified Chinese"),
                    )
                page_range = gr.Radio(
                    choices=[({"All":"全部", "First":"仅首页", "First 5 pages":"前 5 页", "Others":"自定义"}.get(name,name),name) for name in page_map],
                    label="翻译页码", elem_id="page-selection",
                    value=list(page_map.keys())[0],
                )

                page_input = gr.Textbox(
                    label="指定页码", placeholder="例如：1-3, 5, 8-10",
                    visible=False,
                    interactive=True,
                )

                with gr.Column(elem_id="advanced-tools", min_width=0):
                    with gr.Accordion("高级设置", open=False, elem_id="advanced-settings"):
                        threads = gr.Number(
                            label="并发请求数", interactive=True, value=4, minimum=1, maximum=16, precision=0, info="默认 4；出现限流时先降到 1–2，最多 16。"
                        )
                        skip_subset_fonts = gr.Checkbox(
                            label="跳过字体精简", interactive=True, value=False, info="可能缩短处理时间，但导出的文件通常更大。"
                        )
                        ignore_cache = gr.Checkbox(
                            label="忽略翻译缓存", interactive=True, value=False, info="重新请求翻译，可能增加耗时和 API 用量。"
                        )
                        vfont = gr.Textbox(
                            label="公式字体规则（正则表达式）",
                            info="留空使用默认识别；不熟悉正则时保持空白。",
                            interactive=True,
                            value=ConfigManager.get("PDF2ZH_VFONT", ""),
                        )
                        prompt = gr.Textbox(
                            label="自定义翻译提示词", interactive=True, visible=False
                        )
                        use_babeldoc = gr.Checkbox(
                            label="使用 BabelDOC 排版引擎", interactive=True, value=False, info="复杂页面可尝试另一种排版流程，建议先试译首页。"
                        )
                        envs.append(prompt)

                    gr.HTML('<button type="button" data-open-usage-guide>使用指南</button>', elem_id="usage-guide-trigger")

                def on_select_service(service, evt: gr.EventData):
                    translator = service_map[service]
                    _envs = []
                    for i in range(4):
                        _envs.append(gr.update(visible=False, value=""))
                    for i, env in enumerate(translator.envs.items()):
                        label = env[0]
                        value = ConfigManager.get_env_by_translatername(
                            translator, env[0], env[1]
                        )
                        if isinstance(value, str):
                            value = value.strip()
                        visible = True
                        if hidden_gradio_details:
                            if (
                                "MODEL" not in str(label).upper()
                                and value
                                and hidden_gradio_details
                            ):
                                visible = False
                            # Hidden Keys From Gradio
                            if "API_KEY" in label.upper():
                                value = "***"  # We use "***" Present Real API_KEY
                        _envs[i] = gr.update(
                            visible=visible,
                            label="API 密钥" if "API_KEY" in label.upper() else ("模型名称" if "MODEL" in label.upper() else ("服务地址" if "BASE_URL" in label.upper() else label)),
                            value=value,
                            type="password" if "API_KEY" in label.upper() else "text",
                            lines=1,
                        )
                    _envs[-1] = gr.update(visible=translator.CustomPrompt)
                    return _envs

                def on_select_filetype(file_type):
                    return (
                        gr.update(visible=file_type == "File"),
                        gr.update(visible=file_type == "Link"),
                    )

                def on_select_page(choice):
                    if choice == "Others":
                        return gr.update(visible=True)
                    else:
                        return gr.update(visible=False)

                def on_vfont_change(value):
                    ConfigManager.set("PDF2ZH_VFONT", value)
                    return value

                recaptcha_response = gr.Textbox(
                    label="reCAPTCHA Response", elem_id="verify", visible=False
                )
                recaptcha_box = gr.HTML('<div id="recaptcha-box"></div>')
            gr.HTML('<div id="task-status-chip" data-state="ready">已就绪 · 可以开始翻译</div>')
            with gr.Row(elem_id="actions"):
                translate_btn = gr.Button("开始翻译  →", variant="primary", scale=3, elem_id="translate-action")
                cancellation_btn = gr.Button("停止", variant="secondary", scale=1, min_width=60, interactive=False, elem_id="cancel-action")
            gr.HTML('<p class="card-caption">翻译结果会保留在应用中，完成后可在右侧分别导出。</p>')
            with gr.Accordion("关于与开源信息", open=False):
                tech_details_tog = gr.Markdown(tech_details_string, elem_classes=["secondary-text"])
            page_range.select(on_select_page, page_range, page_input)
            service.select(
                on_select_service,
                service,
                envs,
            )
            vfont.change(on_vfont_change, inputs=vfont, outputs=None)
            file_type.select(
                on_select_filetype,
                file_type,
                [file_input, link_input],
                js=(
                    f"""
                    (a,b)=>{{
                        try{{
                            grecaptcha.render('recaptcha-box',{{
                                'sitekey':'{client_key}',
                                'callback':'onVerify'
                            }});
                        }}catch(error){{}}
                        return [a];
                    }}
                    """
                    if flag_demo
                    else ""
                ),
            )

        with gr.Column(scale=8, min_width=450, elem_id="preview-card", elem_classes=["workspace-card"]):
            gr.HTML('<div class="section-heading"><span class="step-number">03</span> 文档预览</div><p class="card-caption">上传后浏览原文，翻译完成后查看译文。</p>')
            preview_documents = gr.State({})
            with gr.Row(elem_id="preview-toolbar"):
                preview_kind = gr.Radio(choices=[("原文", "source"), ("译文", "mono"), ("双语", "dual")], value="source", show_label=False, container=False, scale=4)
                gr.HTML('<button type="button" data-preview-fullscreen>放大预览 ⛶</button>', elem_id="preview-fullscreen")
            with gr.Row(elem_id="preview-controls"):
                previous_page = gr.Button("←", scale=0, min_width=38)
                preview_page = gr.Number(value=1, minimum=1, precision=0, show_label=False, container=False, scale=0, min_width=50)
                preview_page_info = gr.Markdown("暂无文档", elem_id="preview-page-info")
                next_page = gr.Button("→", scale=0, min_width=38)
                preview_zoom = gr.Slider(50, 200, value=100, step=25, label="缩放 %", scale=2, min_width=125)
            preview = gr.HTML(render_preview({}, "source")[0], elem_id="document-preview")
            with gr.Column(elem_id="export-panel", min_width=0):
                output_title = gr.HTML('<div class="export-result-heading">导出结果</div><p class="card-caption">可提前设置两个独立的存储位置。</p>', elem_id="export-details")
                gr.HTML('''<div class="export-destinations">
                  <div class="export-destination"><label for="export-path-mono">译文版存储位置</label>
                    <div class="export-path-row"><input id="export-path-mono" readonly placeholder="未设置 · 导出时选择" aria-label="译文版存储位置">
                    <button type="button" data-export-directory="mono">选择文件夹</button></div></div>
                  <div class="export-destination"><label for="export-path-dual">双语版存储位置</label>
                    <div class="export-path-row"><input id="export-path-dual" readonly placeholder="未设置 · 导出时选择" aria-label="双语版存储位置">
                    <button type="button" data-export-directory="dual">选择文件夹</button></div></div>
                  </div>''', elem_id="export-directories")
                with gr.Row(elem_id="export-actions"):
                    output_file_mono = gr.DownloadButton("导出中文版 PDF", interactive=False, scale=1, elem_id="export-mono")
                    output_file_dual = gr.DownloadButton("导出中英双语 PDF", interactive=False, scale=1, elem_id="export-dual")
                gr.HTML('<p class="card-caption">设置自动记住；同名文件自动编号。</p>', elem_id="export-note")

    # Event handlers
    preview_outputs = [preview, preview_page, preview_page_info]
    preview_kind.change(lambda d, k, z: render_preview(d, k, 1, z), [preview_documents, preview_kind, preview_zoom], preview_outputs, queue=False, show_progress="hidden")
    previous_page.click(lambda d, k, p, z: turn_preview(d, k, p, z, -1), [preview_documents, preview_kind, preview_page, preview_zoom], preview_outputs, queue=False, show_progress="hidden")
    next_page.click(lambda d, k, p, z: turn_preview(d, k, p, z, 1), [preview_documents, preview_kind, preview_page, preview_zoom], preview_outputs, queue=False, show_progress="hidden")
    preview_page.submit(render_preview, [preview_documents, preview_kind, preview_page, preview_zoom], preview_outputs, queue=False, show_progress="hidden")
    preview_zoom.release(render_preview, [preview_documents, preview_kind, preview_page, preview_zoom], preview_outputs, queue=False, show_progress="hidden")
    file_input.upload(
        upload_preview,
        inputs=file_input,
        outputs=[preview, output_file_mono, output_file_dual, output_title, preview_documents, preview_kind, preview_page, preview_page_info],
        js=(
            f"""
            (a,b)=>{{
                try{{
                    grecaptcha.render('recaptcha-box',{{
                        'sitekey':'{client_key}',
                        'callback':'onVerify'
                    }});
                }}catch(error){{}}
                return [a];
            }}
            """
            if flag_demo
            else ""
        ),
    )

    state = gr.State({"session_id": None})

    translate_btn.click(
        translate_file,
        inputs=[
            file_type,
            file_input,
            link_input,
            service,
            lang_from,
            lang_to,
            page_range,
            page_input,
            prompt,
            threads,
            skip_subset_fonts,
            ignore_cache,
            vfont,
            use_babeldoc,
            recaptcha_response,
            state,
            *envs,
        ],
        outputs=[
            output_file_mono,
            preview,
            output_file_dual,
            output_title,
            preview_documents, preview_kind, preview_page, preview_page_info,
        ],
        concurrency_limit=None,
        trigger_mode="once",
    ).then(lambda: None, js="()=>{grecaptcha.reset()}" if flag_demo else "")

    cancellation_btn.click(
        stop_translate_file,
        inputs=[state],
        queue=False,
    )
    demo.load(restore_exports, outputs=[output_file_mono, preview, output_file_dual, output_title, preview_documents, preview_kind, preview_page, preview_page_info], queue=False, api_name=False)


def parse_user_passwd(file_path: str) -> tuple:
    """
    Parse the user name and password from the file.

    Inputs:
        - file_path: The file path to read.
    Outputs:
        - tuple_list: The list of tuples of user name and password.
        - content: The content of the file
    """
    tuple_list = []
    content = ""
    if not file_path:
        return tuple_list, content
    if len(file_path) == 2:
        try:
            with open(file_path[1], "r", encoding="utf-8") as file:
                content = file.read()
        except FileNotFoundError:
            print(f"Error: File '{file_path[1]}' not found.")
    try:
        with open(file_path[0], "r", encoding="utf-8") as file:
            tuple_list = [
                tuple(line.strip().split(",")) for line in file if line.strip()
            ]
    except FileNotFoundError:
        print(f"Error: File '{file_path[0]}' not found.")
    return tuple_list, content


def setup_gui(
    share: bool = False, auth_file: list = ["", ""], server_port=7860
) -> None:
    """
    Setup the GUI with the given parameters.

    Inputs:
        - share: Whether to share the GUI.
        - auth_file: The file path to read the user name and password.

    Outputs:
        - None
    """
    user_list, html = parse_user_passwd(auth_file)
    if flag_demo:
        demo.launch(server_name="0.0.0.0", max_file_size="5mb", inbrowser=True)
    else:
        if len(user_list) == 0:
            try:
                demo.launch(
                    server_name="0.0.0.0",
                    debug=True,
                    inbrowser=True,
                    share=share,
                    server_port=server_port,
                )
            except Exception:
                print(
                    "Error launching GUI using 0.0.0.0.\nThis may be caused by global mode of proxy software."
                )
                try:
                    demo.launch(
                        server_name="127.0.0.1",
                        debug=True,
                        inbrowser=True,
                        share=share,
                        server_port=server_port,
                    )
                except Exception:
                    print(
                        "Error launching GUI using 127.0.0.1.\nThis may be caused by global mode of proxy software."
                    )
                    demo.launch(
                        debug=True, inbrowser=True, share=True, server_port=server_port
                    )
        else:
            try:
                demo.launch(
                    server_name="0.0.0.0",
                    debug=True,
                    inbrowser=True,
                    share=share,
                    auth=user_list,
                    auth_message=html,
                    server_port=server_port,
                )
            except Exception:
                print(
                    "Error launching GUI using 0.0.0.0.\nThis may be caused by global mode of proxy software."
                )
                try:
                    demo.launch(
                        server_name="127.0.0.1",
                        debug=True,
                        inbrowser=True,
                        share=share,
                        auth=user_list,
                        auth_message=html,
                        server_port=server_port,
                    )
                except Exception:
                    print(
                        "Error launching GUI using 127.0.0.1.\nThis may be caused by global mode of proxy software."
                    )
                    demo.launch(
                        debug=True,
                        inbrowser=True,
                        share=True,
                        auth=user_list,
                        auth_message=html,
                        server_port=server_port,
                    )


# For auto-reloading while developing
if __name__ == "__main__":
    logging.basicConfig(level=logging.DEBUG)
    setup_gui()
