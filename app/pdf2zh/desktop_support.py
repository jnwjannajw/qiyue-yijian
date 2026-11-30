"""Shared helpers for bounded failures and desktop output settings."""
import json
import os
from pathlib import Path


def output_directory():
    # Desktop translation artifacts are internal; final destinations are chosen
    # separately by the two native export dialogs.
    working = os.environ.get("PDF2ZH_WORK_DIR")
    if working:
        return Path(working)
    settings = os.environ.get("PDF2ZH_DESKTOP_SETTINGS")
    if settings and Path(settings).exists():
        try:
            value = json.loads(Path(settings).read_text(encoding="utf-8-sig")).get("output_directory")
        except (ValueError, OSError) as exc:
            raise ValueError("无法读取输出目录设置，请重新选择输出文件夹。") from exc
        if value:
            path = Path(value)
            if not path.is_absolute():
                raise ValueError("输出目录必须是完整路径，请重新选择文件夹。")
            return path
    return Path("pdf2zh_files").resolve()


def service_error_message(error):
    if type(error).__name__ == "TranslationTimeoutError":
        return "翻译连续 90 秒没有收到有效结果，已自动停止并释放任务。请检查网络、降低并发数或更换翻译服务。"
    status = getattr(error, "status_code", None)
    if status is None:
        status = getattr(getattr(error, "response", None), "status_code", None)
    if status == 401:
        return "API 密钥验证失败（401），请检查密钥是否有效。"
    if status == 402:
        return "API 账户余额不足（402），请检查服务账户。"
    if status == 403:
        return "API 拒绝访问（403），请检查账户和模型权限。"
    if status == 404:
        return "API 地址或模型不存在（404），请检查服务地址和模型名称。"
    if status == 429:
        return "翻译服务限制请求（429），已停止本次翻译。请稍后重试、降低并发数或更换服务。"
    if status:
        return f"API 请求失败（HTTP {status}），请检查服务配置或稍后重试。"
    chain = error
    while chain is not None:
        name = type(chain).__name__
        if "ProtocolError" in name:
            return "API 请求格式无效，请检查密钥或地址中是否含有换行和空格。"
        if "Timeout" in name:
            return "API 请求超时，已停止重试。请检查网络或稍后重试。"
        chain = chain.__cause__
    if "Connection" in type(error).__name__ or "Connect" in type(error).__name__:
        return "无法连接 API 服务，已停止重试。请检查网络、代理及服务地址。"
    return "翻译失败，请检查服务设置；具体原因见运行日志。"
