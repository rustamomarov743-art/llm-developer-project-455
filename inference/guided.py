"""Guided decoding: структурированный выход локальной модели и его телеметрия."""
from __future__ import annotations

import json
import os
import re
import time
from urllib.parse import urlparse


def _client_config() -> tuple[str, str, str]:
    base_url = os.environ.get("LLM_LOCAL_BASE_URL", "").strip()
    api_key = os.environ.get("LLM_LOCAL_API_KEY", "none")
    stack = os.environ.get("LLM_LOCAL_STACK", "").strip().lower()
    if not stack:
        port = urlparse(base_url).port
        stack = {11434: "ollama", 1234: "lmstudio", 8000: "vllm"}.get(port, "llama.cpp")
    return base_url, api_key, stack


def _loads(content: str) -> dict:
    text = (content or "").strip()
    fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, re.DOTALL | re.IGNORECASE)
    if fenced:
        text = fenced.group(1)
    try:
        value = json.loads(text)
    except (TypeError, ValueError) as error:
        raise ValueError("guided response is not valid JSON") from error
    if not isinstance(value, dict):
        raise ValueError("guided response is not a JSON object")
    return value


def _record_call(trace_id: str, model: str, usage, latency_ms: int) -> None:
    if not trace_id:
        return
    from core import db
    from inference import PROVIDERS, version_of

    local = next((provider for provider in PROVIDERS if provider.name == "local"), None)
    db.execute(
        "insert into llm_calls(trace_id, agent, model, provider, model_version,"
        " input_tokens, output_tokens, latency_ms) values (%s, %s, %s, %s, %s, %s, %s, %s)",
        (
            trace_id,
            "local:prompt_classifier",
            local.model if local is not None else model,
            "local",
            version_of(local) if local is not None else "",
            int(getattr(usage, "prompt_tokens", 0) or 0),
            int(getattr(usage, "completion_tokens", 0) or 0),
            latency_ms,
        ),
    )


async def guided_chat(
    messages: list[dict],
    schema: dict,
    *,
    trace_id: str = "",
    client=None,
) -> dict:
    base_url, api_key, _ = _client_config()
    model = os.environ.get("LLM_LOCAL_MODEL", "").strip()
    owns_client = client is None
    if owns_client:
        import httpx2 as httpx
        from openai import AsyncOpenAI

        client = AsyncOpenAI(
            base_url=base_url,
            api_key=api_key,
            http_client=httpx.AsyncClient(
                trust_env=False,
                timeout=float(os.environ.get("ROUTING_PROMPT_TIMEOUT_SEC", "30")),
            ),
        )

    started = time.perf_counter()
    usage = None
    try:
        request = {
            "model": model,
            "messages": messages,
            "temperature": 0,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "routing_decision", "strict": True, "schema": schema},
            },
        }
        try:
            response = await client.chat.completions.create(**request)
        except Exception as error:  # noqa: BLE001 — OpenAI-совместимые стеки используют разные типы 400
            if getattr(error, "status_code", None) != 400:
                raise
            request.pop("response_format")
            response = await client.chat.completions.create(**request)
        usage = getattr(response, "usage", None)
        return _loads(response.choices[0].message.content)
    finally:
        latency_ms = int((time.perf_counter() - started) * 1000)
        try:
            _record_call(trace_id, model, usage, latency_ms)
        finally:
            if owns_client:
                await client.close()
