"""Детерминированный выбор семантического трека без побочных эффектов."""
from __future__ import annotations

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


def _requested_action(text: str) -> bool:
    for match in _ACTION.finditer(text):
        prefix = text[max(0, match.start() - 40):match.start()]
        if _NEGATION.search(prefix) or _INFORMATIONAL.search(prefix):
            continue
        return True
    return False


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
