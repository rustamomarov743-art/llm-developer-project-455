"""Семантический трек: детерминированные правила и локальный prompt-classifier."""
from __future__ import annotations

import asyncio
import os
import re

TRACKS = ("simple_read", "kb", "action", "complex")

_ACTION = re.compile(
    r"\b(?:заблокируй|заблокировать|блокируй|блокировать|разблокируй|разблокировать|"
    r"оформи|оформить|создай|создать|позови|позвать|"
    r"увеличь|увеличить|подними|поднять|уменьшь|уменьшить|понизь|понизить|"
    r"установи|установить|поставь|поставить|измени|изменить|"
    r"поменяй|поменять|смени|сменить|обнови|обновить|"
    r"отключи|отключить|включи|включить|закрой|закрыть|открой|открыть)\b",
    re.IGNORECASE,
)
_QUOTED = re.compile(r"[«\"'](.*?)[»\"']", re.DOTALL)
_KB = re.compile(
    r"услов|\bправил|инструк|как работ|что означает|расскажи|объясни|"
    r"\bпочему\b|\bкомисси|\bбезопасн|\bтариф|\bльготн|"
    r"\bчто будет\b|\bпоследств|\bблокировк|\bразблокировк",
    re.IGNORECASE,
)
_READ = re.compile(r"\bбаланс", re.IGNORECASE)
_READ_FIELD = re.compile(r"\bлимит|\bкарт|\bсчет|\bсчёт|\bконтакт|\bтелефон|\bпочт", re.IGNORECASE)
_OWN = re.compile(r"\bу меня\b|\bмои\b|\bмой\b|\bмоя\b|\bмоё\b|\bмне\b", re.IGNORECASE)
_TRANSACTION = re.compile(
    r"\bопераци|\bтранзакц|\bсписан|\bплатеж|\bплатёж|\bперевод|"
    r"\bкомисси|\bтрат|\bпоступлен",
    re.IGNORECASE,
)
_INFORMATIONAL = re.compile(r"(?:\bкак(?: мне| можно)?|\bчто будет(?:, если)?)\s*$", re.IGNORECASE)
_NEGATION = re.compile(r"\bне(?:\s+[\w-]+){0,2}\s*$", re.IGNORECASE)
_CONTACT = re.compile(r"\bтелефон|\bпочт|\bконтакт|\be-?mail\b", re.IGNORECASE)
_TICKET = re.compile(r"\bобращени|\bтикет|\bоператор|\bподдержк", re.IGNORECASE)
_COUNTERPARTY = re.compile(
    r"\b(?:операци\w*|транзакц\w*|плат[её]ж\w*|перевод\w*|списани\w*)\s+(?:от\s+)?"
    r"[А-ЯЁ][а-яё]+(?:\s+[А-ЯЁ]\.)?"
)
_COUNTERPARTY_MARKER = re.compile(
    r"\b(?:кому|получател\w*|отправител\w*|контрагент\w*|имени)\s+"
    r"[а-яё]+(?:\s+[а-яё]\.)?",
    re.IGNORECASE,
)
_COUNTERPARTY_INTENT = re.compile(
    r"\b(?:по\s+имени|контрагент\w*|получател\w*|отправител\w*)\b",
    re.IGNORECASE,
)
_OWN_CONTACT = re.compile(r"\b(?:мои|мой|моя|моё|мою|моей)\b|\bу меня\b", re.IGNORECASE)
_EXACT_CONTACT_READ = re.compile(
    r"\bкак(?:ой|ая)\s+(?:у меня\s+)?(?:[\w-]+\s+){0,2}(?:телефон|почт\w*|e-?mail)\b|"
    r"\bпокажи\s+(?:(?:мои|мой|моя|моё|мою)\s+)?(?:телефон|почт\w*|e-?mail)\b",
    re.IGNORECASE,
)
_CONTINUATION = re.compile(
    r"^\s*(?:да|ага|давай|конечно|подтверждаю|подтверди|верно|угу|продолжай|"
    r"нет|не надо|отмена|отменить|откажись|не нужно|стоп)\s*[.!?]?\s*$",
    re.IGNORECASE,
)
_EMAIL_VALUE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE_VALUE = re.compile(r"(?:\+?[78][\s()\-]*)?(?:\d[\s()\-]*){10}")
_NAME_CONTINUATION = re.compile(
    r"^\s*(?:на\s+)?[A-ZА-ЯЁ][\w-]+(?:\s+[A-ZА-ЯЁ]\.)?\s*[.!?]?\s*$"
)
_PII_ACTIVE_ACTIONS = {
    "contacts_update", "transaction_search", "counterparty_search", "find_transactions",
    "ticket_create", "create_ticket", "operator_ticket", "pii_dependent",
}
_TERMINAL_STATES = {"confirmed", "completed", "rejected", "cancelled", "denied", "expired", "replaced"}


def pending_operation(message: str) -> str | None:
    text = (message or "").casefold()
    if _TRANSACTION.search(text) and _COUNTERPARTY_INTENT.search(text):
        return "transaction_search"
    return None


def requires_local(message: str, active_operation=None) -> bool:
    text = (message or "").casefold()
    unquoted = _QUOTED.sub(" ", text)
    action = (
        active_operation.get("action") if isinstance(active_operation, dict)
        else getattr(active_operation, "action", None)
    )
    state = (
        active_operation.get("state") if isinstance(active_operation, dict)
        else getattr(active_operation, "state", None)
    )
    if action in _PII_ACTIVE_ACTIONS and state not in _TERMINAL_STATES:
        if _CONTINUATION.fullmatch(text) or _EMAIL_VALUE.search(text) or _PHONE_VALUE.search(text):
            return True
        if action in {"transaction_search", "counterparty_search", "find_transactions", "pii_dependent"}:
            if _NAME_CONTINUATION.fullmatch(message or ""):
                return True
    requested_action = _requested_action(unquoted)
    if _CONTACT.search(unquoted) and requested_action:
        return True
    if requested_action and (_EMAIL_VALUE.search(unquoted) or _PHONE_VALUE.search(unquoted)):
        return True
    if (
        _CONTACT.search(unquoted)
        and (_OWN_CONTACT.search(unquoted) or _EXACT_CONTACT_READ.search(unquoted))
        and not _ACTION.search(unquoted)
    ):
        return True
    if _TICKET.search(unquoted) and requested_action:
        return True
    return bool(
        _TRANSACTION.search(unquoted)
        and (_COUNTERPARTY.search(message or "") or _COUNTERPARTY_MARKER.search(unquoted))
    )


def _requested_action(text: str) -> bool:
    for match in _ACTION.finditer(text):
        prefix = text[max(0, match.start() - 40):match.start()]
        if _NEGATION.search(prefix) or _INFORMATIONAL.search(prefix):
            continue
        return True
    return False


class PromptClassificationError(ValueError):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


TRACK_SCHEMA = {
    "type": "object",
    "properties": {"track": {"type": "string", "enum": list(TRACKS)}},
    "required": ["track"],
    "additionalProperties": False,
}


async def classify_with_model(message: str, *, trace_id: str = "") -> str:
    from inference import guided

    result = await asyncio.wait_for(
        guided.guided_chat(
            [
                {
                    "role": "system",
                    "content": "Классифицируй запрос банковского чата в один семантический трек. Верни только JSON.",
                },
                {"role": "user", "content": message},
            ],
            TRACK_SCHEMA,
            trace_id=trace_id,
        ),
        timeout=float(os.environ.get("ROUTING_PROMPT_TIMEOUT_SEC", "30")),
    )
    if not isinstance(result, dict) or set(result) != {"track"} or not isinstance(result["track"], str):
        raise PromptClassificationError("invalid_schema")
    track = result["track"]
    if track not in TRACKS:
        raise PromptClassificationError("unknown_track")
    return track


def classify(message: str) -> str:
    text = (message or "").casefold()
    unquoted = _QUOTED.sub(" ", text)
    if _requested_action(unquoted):
        return "action"

    own_read = bool(_READ.search(text) or (_READ_FIELD.search(text) and _OWN.search(text)))
    sources = sum((own_read, bool(_TRANSACTION.search(text)), bool(_KB.search(text))))
    if sources > 1:
        return "complex"
    informational_action = any(
        _INFORMATIONAL.search(text[max(0, match.start() - 40):match.start()])
        for match in _ACTION.finditer(text)
    )
    if _KB.search(text) or informational_action:
        return "kb"
    return "simple_read"
