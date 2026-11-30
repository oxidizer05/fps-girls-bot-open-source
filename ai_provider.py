"""OpenAI Responses boundary. No client or network activity during import."""
import os
from functools import lru_cache

import openai


TEXT_MODEL = os.environ.get("OPENAI_TEXT_MODEL", "gpt-6.1-terra")
TEXT_EFFORT = os.environ.get("OPENAI_TEXT_EFFORT", "none")
RESEARCH_MODEL = os.environ.get("OPENAI_RESEARCH_MODEL", "gpt-6.1-sol")
DIGEST_MODEL = os.environ.get("OPENAI_DIGEST_MODEL", "gpt-6.1-sol")
VISION_MODEL = os.environ.get("OPENAI_VISION_MODEL", "gpt-6.1-terra")


class ModelOutputError(RuntimeError):
    pass


class ModelRefusalError(ModelOutputError):
    pass


@lru_cache(maxsize=1)
def get_client():
    if not os.environ.get("OPENAI_API_KEY"):
        raise ModelOutputError("В Railway не задан OPENAI_API_KEY.")
    return openai.OpenAI(timeout=180.0, max_retries=1)


def generate(*, model, instructions, input, max_output_tokens, effort,
             schema=None, schema_name="result", search_limit=None, client=None):
    params = dict(model=model, instructions=instructions, input=input,
                  max_output_tokens=max_output_tokens, reasoning={"effort": effort}, store=False)
    if schema is not None:
        params["text"] = {"format": {"type": "json_schema", "name": schema_name,
                                     "schema": schema, "strict": True}}
    if search_limit is not None:
        params.update(tools=[{"type": "web_search"}], tool_choice="required",
                      max_tool_calls=search_limit)
    selected = client if client is not None else get_client()
    try:
        if search_limit is not None:
            # Research can take minutes; streaming keeps the connection alive.
            with selected.responses.stream(**params) as stream:
                try:
                    return stream.get_final_response()
                except RuntimeError as error:
                    # The SDK raises this on terminal incomplete/failed events
                    # or EOF without response.completed, before response_text.
                    raise ModelOutputError("OpenAI не завершил поток ответа. Повтори запрос позже.") from error
        return selected.responses.create(**params)
    except openai.APIStatusError as error:
        print(f"OpenAI HTTP {error.status_code}, request_id={error.request_id}")
        raise ModelOutputError(api_error_message(error)) from error
    except openai.APIConnectionError as error:
        raise ModelOutputError("Нет связи с OpenAI. Повтори запрос позже.") from error


def response_text(response):
    """Reject refusals, incomplete/failed responses and empty output before drafts."""
    output = getattr(response, "output", None) or []
    for item in output:
        if getattr(item, "type", None) == "message":
            if any(getattr(block, "type", None) == "refusal" for block in item.content):
                raise ModelRefusalError("OpenAI отказался подготовить ответ.")
    if getattr(response, "status", None) != "completed":
        raise ModelOutputError("OpenAI не завершил ответ. Повтори запрос позже.")
    text = getattr(response, "output_text", "")
    if not isinstance(text, str) or not text.strip():
        raise ModelOutputError("OpenAI вернул пустой ответ.")
    return text


def api_error_message(error):
    """Do not forward raw provider bodies (which may include private request data)."""
    status = getattr(error, "status_code", None)
    if status in (401, 403):
        return f"OpenAI: ошибка доступа {status}. Проверь ключ и доступ проекта к модели."
    if status == 429:
        return "OpenAI: лимит запросов или средств. Проверь Billing и Limits проекта."
    if status == 404:
        return "OpenAI: модель недоступна. Проверь настройки OPENAI_*_MODEL в Railway."
    return f"OpenAI ответил ошибкой {status or 'API'}. Повтори запрос позже."
