"""Пул моделей, сквозная маршрутизация хода и failover."""
from __future__ import annotations

import asyncio
import json
import os
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent


@dataclass
class Provider:
    name: str
    model: str
    client: Any
    cooldown_until: float = 0.0

    def live(self) -> bool:
        return time.monotonic() >= self.cooldown_until

    def cool_down(self) -> None:
        self.cooldown_until = time.monotonic() + float(os.environ.get("LLM_FAILOVER_COOLDOWN_SEC", "60"))

    def describe(self) -> dict:
        return {"name": self.name, "model": self.model}


@dataclass(frozen=True)
class RoutingDecision:
    trace_id: str
    track: str
    mode: str
    provider_override: str | None
    routing_reason: str
    effective_classifier: str
    fallback: bool = False
    fallback_reason: str | None = None


PROVIDERS: list[Provider] = []
TRACE_PROVIDERS: dict[str, str] = {}
TRACE_ROUTES: dict[str, RoutingDecision] = {}


def setup_pool() -> list[Provider]:
    import httpx2 as httpx
    from openai import AsyncOpenAI

    pool = []
    for raw_name in os.environ.get("LLM_PROVIDER_ORDER", "cloud,local").split(","):
        name = raw_name.strip().lower()
        if not name:
            continue
        prefix = f"LLM_{name.upper()}_"
        base_url = os.environ.get(prefix + "BASE_URL", "").strip()
        model = os.environ.get(prefix + "MODEL", "").strip()
        if not base_url or not model:
            continue
        client = AsyncOpenAI(
            base_url=base_url,
            api_key=os.environ.get(prefix + "API_KEY", "none"),
            http_client=httpx.AsyncClient(trust_env=False, timeout=180),
        )
        if name == "cloud" and os.environ.get("ANONYMIZE_CLOUD", "1") != "0":
            from inference.anonymizer import MaskedAsyncOpenAI

            client = MaskedAsyncOpenAI(client)
        pool.append(Provider(name, model, client))
    if not pool:
        raise SystemExit("пустой пул провайдеров: настройте LLM_PROVIDER_ORDER и LLM_<ИМЯ>_*")
    PROVIDERS[:] = pool
    TRACE_PROVIDERS.clear()
    TRACE_ROUTES.clear()
    return PROVIDERS


def enabled() -> bool:
    return bool(PROVIDERS)


def resolve(trace_id: str, agent_id: str = "") -> Provider:
    if not PROVIDERS:
        raise RuntimeError("пул провайдеров не настроен")

    pinned = TRACE_PROVIDERS.get(trace_id, "")
    route = TRACE_ROUTES.get(trace_id)
    if route is not None and route.routing_reason == "pii_required":
        local = next((p for p in PROVIDERS if p.name == "local"), None)
        if local is None or not local.live():
            raise RuntimeError("local provider required by pii_required is unavailable")
        if trace_id:
            TRACE_PROVIDERS[trace_id] = local.name
        return local
    preferred = route.provider_override if route else None
    ordered = sorted(
        PROVIDERS,
        key=lambda p: (p.name != preferred, p.name != pinned),
    )
    live = [p for p in PROVIDERS if p.live()]
    if not live:
        raise RuntimeError("все провайдеры недоступны")
    selected = next((p for p in ordered if p.live()), live[0])
    if trace_id:
        TRACE_PROVIDERS[trace_id] = selected.name
    return selected


def _prompt_failure_reason(error: Exception) -> str:
    import httpx2 as httpx
    from openai import APIConnectionError, APITimeoutError

    from inference import router

    if isinstance(error, router.PromptClassificationError):
        return error.reason
    if isinstance(error, (asyncio.TimeoutError, TimeoutError, httpx.TimeoutException, APITimeoutError)):
        return "timeout"
    if isinstance(error, (ConnectionError, OSError, httpx.NetworkError, APIConnectionError)):
        return "transport_error"
    if isinstance(error, ValueError):
        return "malformed_json"
    return "classifier_error"


async def route_turn(
    trace_id: str,
    message: str,
    *,
    who: str | None = None,
    session_id: str | None = None,
    active_operation=None,
) -> RoutingDecision:
    existing = TRACE_ROUTES.get(trace_id)
    if existing is not None:
        return existing

    mode = os.environ.get("ROUTING_MODE", "off").strip().lower()
    if mode not in ("off", "rule", "prompt"):
        raise ValueError(f"неизвестный ROUTING_MODE: {mode}")

    from inference import router

    try:
        pii_required = router.requires_local(message, active_operation)
    except Exception:  # noqa: BLE001 — неизвестный результат safety означает обязательную локаль
        pii_required = True
        if who is not None:
            from app import audit

            audit.append(
                who, "pii_safety", "error", trace_id=trace_id, session_id=session_id,
                detail="detector_failed",
            )
    if mode == "prompt":
        try:
            track = await router.classify_with_model(message, trace_id=trace_id)
            effective_classifier = "prompt"
            fallback_reason = None
        except Exception as error:  # noqa: BLE001 — живой ход использует объяснимый rule fallback
            track = router.classify(message)
            effective_classifier = "rule"
            fallback_reason = _prompt_failure_reason(error)
        decision = RoutingDecision(
            trace_id, track, mode, "local" if pii_required else ("cloud" if track == "complex" else "local"),
            "pii_required" if pii_required else "semantic_track", effective_classifier,
            fallback=fallback_reason is not None, fallback_reason=fallback_reason,
        )
    elif mode == "off":
        decision = RoutingDecision(
            trace_id, "", mode, "local" if pii_required else None,
            "pii_required" if pii_required else "pool_order", "none",
        )
    else:
        track = router.classify(message)
        if track not in router.TRACKS:
            raise ValueError(f"неизвестный семантический трек: {track}")
        override = "local" if pii_required else ("cloud" if track == "complex" else "local")
        decision = RoutingDecision(
            trace_id, track, mode, override,
            "pii_required" if pii_required else "semantic_track", "rule",
        )

    TRACE_ROUTES[trace_id] = decision
    if who is not None:
        from app import audit

        audit.append(
            who,
            "routing",
            "fallback" if decision.fallback else "routed",
            trace_id=trace_id,
            session_id=session_id,
            args={
                "mode": decision.mode,
                "effective_classifier": decision.effective_classifier,
                "track": decision.track,
                "provider_override": decision.provider_override,
                "routing_reason": decision.routing_reason,
                "fallback": decision.fallback,
                "fallback_reason": decision.fallback_reason,
            },
        )
    if decision.provider_override and not (
        active_operation is not None and decision.routing_reason == "pii_required"
    ):
        resolve(trace_id, "routing")
    return decision


def version_of(provider: Provider) -> str:
    try:
        data = json.loads((ROOT / "versions.json").read_text(encoding="utf-8"))
        release = data.get("releases", {}).get(data.get("current", ""), {})
        if release.get("provider", {}).get("name") == provider.name:
            return data.get("current", "")
    except (OSError, ValueError):
        pass
    return ""


def _retryable(error: Exception) -> bool:
    status = getattr(error, "status_code", None)
    if status is not None:
        return status == 429 or 500 <= status < 600
    try:
        import httpx2 as httpx
    except ImportError:  # pragma: no cover
        import httpx
    return isinstance(error, (httpx.TimeoutException, httpx.NetworkError))


async def run(agent, run_input, *, trace_id: str = "", agent_id: str = "") -> tuple[Any, Provider]:
    from agents import Runner
    from agents.models.openai_chatcompletions import OpenAIChatCompletionsModel

    selected = resolve(trace_id, agent_id)
    route = TRACE_ROUTES.get(trace_id)
    pii_required = route is not None and route.routing_reason == "pii_required"
    candidates = [selected] if pii_required else [
        selected, *(p for p in PROVIDERS if p is not selected and p.live())
    ]
    last_error: Exception | None = None
    for provider in candidates:
        model = OpenAIChatCompletionsModel(model=provider.model, openai_client=provider.client)
        try:
            result = await Runner.run(replace(agent, model=model), run_input)
            if trace_id:
                TRACE_PROVIDERS[trace_id] = provider.name
            return result, provider
        except Exception as error:  # noqa: BLE001 — тип исключения зависит от OpenAI-совместимого стека
            if not _retryable(error):
                raise
            provider.cool_down()
            last_error = error
    if pii_required:
        raise RuntimeError("local provider required by pii_required is unavailable") from last_error
    raise RuntimeError("все провайдеры недоступны") from last_error
