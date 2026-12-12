"""Необратимое маскирование контекста перед облачным провайдером."""
from __future__ import annotations

import copy
import json
import os
import re

_ACCOUNT = re.compile(r"(?<!\d)(?:\d[\s-]*){20}(?!\d)")
_CARD = re.compile(r"(?<!\d)(?:\d[\s-]*){16}(?!\d)")
_PHONE = re.compile(r"(?<!\d)(?:\+7|8)[\s()\-]*(?:\d[\s()\-]*){10}(?!\d)")
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b", re.IGNORECASE)
_COUNTERPARTY = re.compile(
    r"\b(?:перевод|от)\s+([A-ZА-ЯЁ][a-zа-яё-]+(?:\s+[A-ZА-ЯЁ]\.)?)",
    re.IGNORECASE,
)
_NAME_FORMS = {
    "анна": r"Анн(?:а|ы|е|у|ой)",
    "борис": r"Борис(?:а|у|ом|е)?",
}


def _known_names() -> list[str]:
    from core import db
    from services import store

    names = list(store.clients_all_names())
    rows = db.fetchall(
        "SELECT DISTINCT description FROM transactions WHERE description IS NOT NULL", ()
    )
    for row in rows:
        description = row.get("description", "")
        for match in _COUNTERPARTY.finditer(description):
            names.append(match.group(1))
    return sorted(set(names), key=len, reverse=True)


def mask_text(text: str) -> str:
    masked = _ACCOUNT.sub("[ACCOUNT]", text)
    masked = _CARD.sub("[CARD]", masked)
    masked = _PHONE.sub("[PHONE]", masked)
    masked = _EMAIL.sub("[EMAIL]", masked)
    for name in _known_names():
        pattern = _NAME_FORMS.get(name.casefold(), re.escape(name))
        masked = re.sub(
            rf"(?<![\w]){pattern}(?![\w])", "[NAME]", masked, flags=re.IGNORECASE
        )
    return masked


def _mask_content(value):
    if isinstance(value, str):
        return mask_text(value)
    if isinstance(value, list):
        return [_mask_content(item) for item in value]
    if isinstance(value, dict):
        return {key: _mask_content(item) for key, item in value.items()}
    return copy.deepcopy(value)


def mask_messages(messages: list[dict]) -> list[dict]:
    masked = copy.deepcopy(messages)
    for message in masked:
        if "content" in message:
            message["content"] = _mask_content(message["content"])
        for tool_call in message.get("tool_calls") or []:
            function = tool_call.get("function") or {}
            if isinstance(function.get("arguments"), str):
                function["arguments"] = mask_text(function["arguments"])
    return masked


class _MaskedCompletions:
    def __init__(self, completions):
        self._completions = completions

    async def create(self, *args, **kwargs):
        if "messages" in kwargs:
            kwargs["messages"] = mask_messages(kwargs["messages"])
        if os.environ.get("ANONYMIZE_LOG") == "1":
            print(json.dumps(kwargs, ensure_ascii=False, default=str))
        return await self._completions.create(*args, **kwargs)


class _MaskedChat:
    def __init__(self, chat):
        self._chat = chat
        self.completions = _MaskedCompletions(chat.completions)

    def __getattr__(self, name):
        return getattr(self._chat, name)


class MaskedAsyncOpenAI:
    def __init__(self, client):
        self._client = client
        self.chat = _MaskedChat(client.chat)

    def __getattr__(self, name):
        return getattr(self._client, name)
