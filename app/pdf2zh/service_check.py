"""Local configuration validation and a bounded, document-free API probe."""
from urllib.parse import urlparse
from pdf2zh.config import ConfigManager
from pdf2zh.desktop_support import service_error_message


def resolve_settings(translator, values):
    settings = {}
    for (name, default), value in zip(translator.envs.items(), values):
        if value == "***":
            value = ConfigManager.get_env_by_translatername(translator, name, default)
        settings[name] = value.strip() if isinstance(value, str) else value
    return settings


def validate_settings(translator, settings):
    for name, default in translator.envs.items():
        value = settings.get(name, default)
        if isinstance(value, str) and any(c in value for c in "\r\n"):
            raise ValueError("密钥、模型或服务地址中不能包含换行，请检查设置。")
        if "API_KEY" in name and not value and translator.name != "openailiked":
            raise ValueError("请先填写 API 密钥。")
        if "MODEL" in name and not value:
            raise ValueError("请先填写模型名称。")
        if ("BASE_URL" in name or name == "OLLAMA_HOST") and value:
            address = urlparse(value)
            if address.scheme not in ("http", "https") or not address.hostname:
                raise ValueError("服务地址需以 http:// 或 https:// 开头，并包含有效主机名。")


def test_connection(translator, values):
    settings = resolve_settings(translator, values)
    try:
        validate_settings(translator, settings)
        from pdf2zh.translator import OpenAITranslator
        if not issubclass(translator, OpenAITranslator):
            return "配置检查通过。此服务暂不支持连接探测，建议选择“仅首页”试译。"
        engine = translator("en", "zh", "", envs=settings)
        client = engine.client.with_options(timeout=12, max_retries=0)
        try:
            models = client.models.list()
            names = {item.id for item in models.data}
            if engine.model not in names:
                available='、'.join(sorted(names)[:8]) or '服务未返回模型名称'
                return "服务连接成功。当前模型名称未出现在列表中，可能是兼容别名，不能据此判断不可用。可正常提交翻译，或先试译首页。服务返回："+available
            return "连接成功，密钥验证通过，模型可见。建议先试译首页以确认实际翻译和排版效果。"
        finally:
            client.close()
    except ValueError as error:
        return str(error)
    except Exception as error:
        return service_error_message(error)
