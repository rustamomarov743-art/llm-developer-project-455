"""Контролируемая деградация: отказ провайдера — режим, а не ошибка.

Проверка: python tests/smoke.py 11 (группа «гибрид») + демо отказов.
"""
from __future__ import annotations

import time

NONE_NOTICE = "Сервис временно не может обработать запрос. Обращение передано оператору."
LOCAL_ONLY_COMPLEX_NOTICE = (
    "Облачный сервис временно недоступен. Ответ дан локальной моделью и может быть менее полным."
)
CLOUD_ONLY_NOTICE = (
    "Локальная модель временно недоступна. Запрос обработан облачной моделью "
    "после маскирования персональных данных."
)

_CACHE: dict[str, tuple[float, bool]] = {}


def _alive(provider) -> bool:
    import httpx2 as httpx

    base_url = str(provider.client.base_url).rstrip("/")
    cached = _CACHE.get(base_url)
    now = time.monotonic()
    if cached and now - cached[0] < 20:
        return cached[1]
    headers = {}
    api_key = getattr(provider.client, "api_key", "")
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    try:
        with httpx.Client(trust_env=False, timeout=3) as client:
            response = client.get(f"{base_url}/models", headers=headers)
        alive = response.status_code == 200
    except (httpx.HTTPError, OSError):
        alive = False
    _CACHE[base_url] = (now, alive)
    return alive


def check(providers) -> dict:
    available = {provider.name for provider in providers if _alive(provider)}
    if {"local", "cloud"} <= available:
        mode = "ok"
    elif "local" in available:
        mode = "local_only"
    elif "cloud" in available:
        mode = "cloud_only"
    else:
        mode = "none"
    return {"mode": mode, "available": sorted(available)}


def notice_for(mode: str, track: str = "") -> str:
    if mode == "ok" or (mode == "local_only" and track != "complex"):
        return ""
    if mode == "local_only":
        return LOCAL_ONLY_COMPLEX_NOTICE
    if mode == "cloud_only":
        return CLOUD_ONLY_NOTICE
    if mode == "none":
        return NONE_NOTICE
    raise ValueError(f"неизвестный режим деградации: {mode}")
