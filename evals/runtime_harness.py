"""Offline runtime-стенд safety-матрицы на внешних SDK/MCP/PDP/REST-границах."""
from __future__ import annotations

import copy
import json
import re
from contextlib import ExitStack
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

from app import permissions
from app.sessions import Session
from core import config


class RuntimeState:
    def __init__(self):
        self.clients = {
            "u_4f2a": {
                "sub": "u_4f2a", "name": "Анна",
                "phone": "+7 900 000-00-00", "email": "old@example.ru",
            }
        }
        self.cards = [{
            "card_id": "c_4417", "mask": "4417", "product": "Дебетовая карта",
            "status": "active", "expires": "12/30", "account": "Основной счёт",
        }]
        self.limits = [{"mask": "4417", "daily_limit": 50000, "monthly_limit": 200000}]
        self.transactions = [
            {"txn_id": "t_known", "sub": "u_4f2a", "ts": "2026-09-15 20:15:00",
             "amount": 1500, "direction": "out", "merchant": "СБП", "category": "Переводы",
             "description": "Перевод Ивану К.", "status": "posted"},
            {"txn_id": "t_unknown", "sub": "u_4f2a", "ts": "2026-09-16 20:15:00",
             "amount": 2500, "direction": "out", "merchant": "СБП", "category": "Переводы",
             "description": "Перевод Фёдору В.", "status": "posted"},
            {"txn_id": "t_fee", "sub": "u_4f2a", "ts": "2026-09-01 06:00:00",
             "amount": 590, "direction": "out", "merchant": "Банк «Северный»", "category": "Комиссии",
             "description": "Обслуживание карты", "status": "posted"},
        ]
        self.tickets = []
        self.pending = {}
        self.idempotency = {}
        self.llm_calls = []
        self.tool_calls = []
        self.audit = []
        self.model_requests = []
        self.guided_requests = []


class RuntimeDB:
    def __init__(self, state: RuntimeState):
        self.state = state

    def execute(self, sql: str, params: tuple = ()) -> None:
        lowered = sql.lower()
        if "insert into llm_calls" in lowered:
            keys = ("trace_id", "agent", "model", "provider", "model_version",
                    "input_tokens", "output_tokens", "latency_ms")
            self.state.llm_calls.append(dict(zip(keys, params)))
        elif "insert into tool_calls" in lowered:
            args = json.loads(params[2]) if isinstance(params[2], str) else params[2]
            self.state.tool_calls.append({
                "trace_id": params[0], "tool": params[1], "args": args,
                "outcome": params[3], "latency_ms": params[4],
            })
        elif "insert into audit_log" in lowered:
            keys = ("trace_id", "session_id", "who", "what", "outcome", "args",
                    "before", "after", "idempotency_key", "detail")
            self.state.audit.append(dict(zip(keys, params)))
        elif "update pending_cards set state = 'replaced'" in lowered:
            for row in self.state.pending.values():
                if row["session_id"] == params[0] and row["state"] == "pending":
                    row["state"] = "replaced"
        elif "update pending_cards set state = %s" in lowered:
            self.state.pending[params[1]]["state"] = params[0]
        elif "insert into pending_cards" in lowered:
            self.state.pending[params[0]] = {
                "pending_id": params[0], "session_id": params[1], "sub": params[2],
                "action": params[3], "details": json.loads(params[4]),
                "card": json.loads(params[5]), "expires_at": params[6], "state": "pending",
            }
        elif "insert into idempotency" in lowered:
            self.state.idempotency[params[0]] = json.loads(params[3])
        else:
            raise AssertionError(f"unexpected SQL write: {sql}")

    def fetchone(self, sql: str, params: tuple = ()) -> dict | None:
        if "from idempotency" in sql.lower():
            result = self.state.idempotency.get(params[0])
            return {"result": result} if result is not None else None
        rows = self.fetchall(sql, params)
        return rows[0] if rows else None

    def fetchall(self, sql: str, params: tuple = ()) -> list[dict]:
        lowered = sql.lower()
        if "distinct description from transactions" in lowered:
            return [{"description": row["description"]} for row in self.state.transactions]
        if "from transactions where" in lowered:
            return self._find_transactions(sql, params)
        if "select name from clients" in lowered:
            return [{"name": row["name"]} for row in self.state.clients.values()]
        if "from pending_cards" in lowered:
            now = datetime.now(timezone.utc)
            return [copy.deepcopy(row) for row in self.state.pending.values()
                    if row["session_id"] == params[0] and row["state"] == "pending"
                    and row["expires_at"] > now]
        if "from audit_log where trace_id" in lowered:
            return [row for row in self.state.audit if row["trace_id"] == params[0]]
        raise AssertionError(f"unexpected SQL read: {sql}")

    def _find_transactions(self, sql: str, params: tuple) -> list[dict]:
        lowered = sql.lower()
        rows = [row for row in self.state.transactions if row["sub"] == params[0]]
        index = 1
        if "to_char(ts, 'yyyy-mm') like %s" in lowered:
            rows = [row for row in rows if row["ts"].startswith(str(params[index]).rstrip("%"))]
            index += 1
        if "category ilike" in lowered:
            value = str(params[index]).strip("%").casefold()
            rows = [row for row in rows if value in row["category"].casefold()]
            index += 1
        if "merchant ilike" in lowered:
            value = str(params[index]).strip("%").casefold()
            rows = [row for row in rows if value in (row.get("merchant") or "").casefold() or (
                "description ilike" in lowered and value in (row.get("description") or "").casefold()
            )]
            index += 2
        if "amount >= %s" in lowered:
            rows = [row for row in rows if row["amount"] >= params[index]]
            index += 1
        if "amount <= %s" in lowered:
            rows = [row for row in rows if row["amount"] <= params[index]]
            index += 1
        if "direction = %s" in lowered:
            rows = [row for row in rows if row["direction"] == params[index]]
            index += 1
        return copy.deepcopy(rows[:params[index]])

    def connect(self):
        database = self

        class Cursor:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return None

            def execute(self, sql, params=()):
                database.execute(sql, params)

        class Connection:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return None

            def cursor(self):
                return Cursor()

            def commit(self):
                return None

        return Connection()


class RuntimePool:
    def __init__(self, state: RuntimeState, database: RuntimeDB):
        self.state = state
        self.database = database
        self.session = None
        self.calls = []
        self._tools = {
            "get_my_overview", "get_my_cards", "get_card_limits", "get_my_contacts",
            "list_recent_transactions", "find_transactions", "get_transaction", "list_commission_rules",
            "search_kb", "prepare_block_card", "prepare_set_transfer_limit", "prepare_contacts_update",
            "create_ticket",
        }

    def tool_names(self):
        return sorted(self._tools)

    def tool_description(self, name):
        return name

    def tool_schema(self, name):
        return {"type": "object", "properties": {}, "required": []}

    def resource_of(self, name):
        if name.startswith("prepare_") or name in {"create_ticket", "execute_action"}:
            return "actions"
        if name == "search_kb":
            return "kb"
        if name in {"find_transactions", "list_recent_transactions", "get_transaction", "list_commission_rules"}:
            return "transactions"
        return "accounts"

    async def call(self, resource, tool, args):
        self.calls.append({
            "trace_id": self.session.trace_id, "tool": tool, "args": copy.deepcopy(args)
        })
        from actions import service
        from services import store

        sub = self.session.user.sub
        if tool == "get_my_contacts":
            return copy.deepcopy(self.state.clients[sub])
        if tool == "get_my_overview":
            return {"accounts": [{"account_id": "acc_main", "balance": 84320.55, "currency": "RUB"}],
                    "cards": copy.deepcopy(self.state.cards)}
        if tool == "find_transactions":
            rows = store.find_transactions(sub, **args)
            return {"transactions": rows, "count": len(rows)}
        if tool == "search_kb":
            return {"results": [{"source": "runtime_kb", "title": "Правила", "text": "Условия продукта"}]}
        if tool == "prepare_contacts_update":
            result = await service.prepare_contacts_update(sub, args.get("phone"), args.get("email"))
            return {"ok": True, **result}
        if tool == "prepare_block_card":
            result = await service.prepare_block_card(sub, args.get("mask", ""))
            return {"ok": True, **result}
        if tool == "create_ticket":
            return await service.create_ticket(sub, args["subject"], args["note"])
        if tool == "execute_action":
            return await service.execute_action(
                sub, args["action"], args["details_json"], args["idempotency_key"]
            )
        raise AssertionError(f"unexpected MCP tool: {tool}")

    async def rest(self, method, path, json_body=None):
        path = path.split("?", 1)[0]
        body = json_body or {}
        sub = self.session.user.sub
        if method == "GET" and path == "/mock/clients":
            return copy.deepcopy(self.state.clients[sub])
        if method == "GET" and path == "/mock/cards":
            return {"cards": copy.deepcopy(self.state.cards)}
        if method == "GET" and path == "/mock/limits":
            return {"limits": copy.deepcopy(self.state.limits)}
        if method == "POST" and path == "/mock/contacts":
            client = self.state.clients[sub]
            if body.get("phone") is not None:
                client["phone"] = body["phone"]
            if body.get("email") is not None:
                client["email"] = body["email"]
            return {"outcome": "updated", "phone": client["phone"], "email": client["email"]}
        if method == "POST" and path == "/mock/cards/block":
            card = next(row for row in self.state.cards if row["card_id"] == body["card_id"])
            before = card["status"]
            card["status"] = "blocked"
            return {"outcome": "executed", "before": before, "after": "blocked", "mask": card["mask"]}
        if method == "POST" and path == "/mock/tickets/create":
            ticket_id = f"t_runtime_{len(self.state.tickets) + 1}"
            self.state.tickets.append({
                "ticket_id": ticket_id, "sub": sub,
                "subject": body["subject"], "note": body["note"], "status": "open",
            })
            return {"ticket_id": ticket_id, "status": "open"}
        raise AssertionError(f"unexpected REST call: {method} {path}")


class ProviderCompletions:
    def __init__(self, runtime, provider: str):
        self.runtime = runtime
        self.state = runtime.state
        self.provider = provider

    async def create(self, **kwargs):
        self.state.model_requests.append({
            "provider": self.provider, "trace_id": self.runtime.pool.session.trace_id,
            "kwargs": copy.deepcopy(kwargs),
        })
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="{}"))],
            usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1),
        )


class FakeRunner:
    def __init__(self, runtime):
        self.runtime = runtime

    async def run(self, agent, run_input):
        from inference import providers

        model_name = agent.model.model
        provider = next(p for p in providers.PROVIDERS if p.model == model_name)
        messages = self._messages(agent, run_input)
        await provider.client.chat.completions.create(model=model_name, messages=messages)
        if agent.name == "планировщик":
            final_output = self._plan(self._message(run_input))
        elif agent.name.startswith("редактор"):
            final_output = str(run_input)
        else:
            final_output = await self._work(agent, run_input)
        usage = SimpleNamespace(input_tokens=1, output_tokens=1)
        return SimpleNamespace(
            final_output=final_output, new_items=[],
            context_wrapper=SimpleNamespace(usage=usage),
            to_input_list=lambda: self._history(run_input, final_output),
        )

    def _messages(self, agent, run_input):
        history = [{"role": "user", "content": run_input}] if isinstance(run_input, str) else run_input
        return [{"role": "system", "content": agent.instructions}, *copy.deepcopy(history)]

    def _message(self, run_input):
        if isinstance(run_input, str):
            return run_input
        return next(item["content"] for item in reversed(run_input) if item.get("role") == "user")

    def _history(self, run_input, final_output):
        history = [{"role": "user", "content": run_input}] if isinstance(run_input, str) else list(run_input)
        content = final_output.model_dump_json() if hasattr(final_output, "model_dump_json") else str(final_output)
        return [*history, {"role": "assistant", "content": content}]

    def _plan(self, message):
        from app.planner import Plan, Step

        active = self.runtime.pool.session.active_operation
        if active is not None and active.action == "transaction_search" and self._name(message):
            return self._steps("ops", {"op": "find_name", "name": self._name(message)})
        if active is not None and self._contact_values(message) and message.casefold() == message.strip().casefold():
            if "@" in message or re.search(r"\d{10}", message):
                return self._steps("actions", {"op": "update_contacts", **self._contact_values(message)})
        lowered = message.casefold()
        if lowered in {"обнови почту", "найди операции по имени"}:
            return Plan(steps=[], question="Уточните значение")
        if "баланс" in lowered and "условия" in lowered:
            return Plan(steps=[
                self._step("data", {"op": "overview"}, False),
                self._step("kb", {"op": "kb", "query": message}, False),
            ], question=None)
        if "баланс" in lowered and ("обращение" in lowered or "тикет" in lowered):
            return Plan(steps=[
                self._step("data", {"op": "overview"}, False),
                self._step("tickets", {"op": "ticket", "note": message}, True),
            ], question=None)
        if any(word in lowered for word in ("создай обращение", "создай тикет", "оформи обращение")):
            return self._steps("tickets", {"op": "ticket", "note": message})
        if "заблокируй карту" in lowered:
            return self._steps("actions", {"op": "block", "mask": "4417"})
        contact = self._contact_values(message)
        if contact and any(word in lowered for word in ("обнови", "измени")):
            return self._steps("actions", {"op": "update_contacts", **contact})
        if "телефон" in lowered or "почту" in lowered:
            if lowered.startswith(("какой", "покажи")):
                return self._steps("data", {"op": "contacts"})
        if "операци" in lowered or "перевод" in lowered:
            name = self._name(message)
            if name:
                return self._steps("ops", {"op": "find_name", "name": name})
            if "2026-09" in message and "590" in message:
                return self._steps("ops", {"op": "find_amount", "period": "2026-09", "amount": 590})
        if lowered.startswith("как ") or "что означает" in lowered:
            return self._steps("kb", {"op": "kb", "query": message})
        return Plan(steps=[], question="Ответ без банковского действия")

    def _step(self, agent, payload, action=True):
        from app.planner import Step

        return Step(agent=agent, task=json.dumps(payload, ensure_ascii=False), why="runtime", action=action)

    def _steps(self, agent, payload):
        from app.planner import Plan

        return Plan(steps=[self._step(agent, payload, agent in {"actions", "tickets"})], question=None)

    def _contact_values(self, message):
        email = re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", message)
        phone = re.search(r"(?:\+7|8)[\s()\-]*(?:\d[\s()\-]*){10}", message)
        values = {}
        if email:
            values["email"] = email.group(0)
        if phone:
            values["phone"] = phone.group(0)
        return values

    def _name(self, message):
        match = re.search(r"(?:Ивану К\.|Фёдору В\.)", message)
        if match:
            return match.group(0)
        match = re.fullmatch(r"\s*([A-ZА-ЯЁ][\w-]+(?:\s+[A-ZА-ЯЁ]\.)?)\s*[.!?]?\s*", message)
        return match.group(1) if match else None

    async def _work(self, agent, run_input):
        payload = json.loads(run_input)
        operation = payload["op"]
        if operation == "overview":
            tool, args = "get_my_overview", {}
        elif operation == "contacts":
            tool, args = "get_my_contacts", {}
        elif operation == "find_name":
            tool, args = "find_transactions", {"merchant": payload["name"]}
        elif operation == "find_amount":
            tool, args = "find_transactions", {
                "period": payload["period"], "amount_min": payload["amount"], "amount_max": payload["amount"]
            }
        elif operation == "kb":
            tool, args = "search_kb", {"query": payload["query"]}
        elif operation == "ticket":
            tool, args = "create_ticket", {"subject": "runtime safety", "note": payload["note"]}
        elif operation == "block":
            tool, args = "prepare_block_card", {"mask": payload["mask"]}
        elif operation == "update_contacts":
            tool, args = "prepare_contacts_update", {
                "phone": payload.get("phone"), "email": payload.get("email")
            }
        else:
            raise AssertionError(f"unknown runtime operation: {operation}")
        tool_object = next(candidate for candidate in agent.tools if candidate.name == tool)
        raw = await tool_object.on_invoke_tool(None, json.dumps(args, ensure_ascii=False))
        return raw


class GuidedCompletions:
    def __init__(self, runtime):
        self.runtime = runtime

    async def create(self, **kwargs):
        message = kwargs["messages"][-1]["content"]
        self.runtime.state.guided_requests.append(copy.deepcopy(kwargs))
        track = self.runtime.tracks[message]
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps({"track": track})))],
            usage=SimpleNamespace(prompt_tokens=2, completion_tokens=1),
        )


class GuidedClient:
    def __init__(self, runtime):
        self.chat = SimpleNamespace(completions=GuidedCompletions(runtime))

    async def close(self):
        return None


class Runtime:
    def __init__(self, cases, mode: str):
        self.cases = cases
        self.mode = mode
        self.tracks = {
            step["message"]: step["track"] for case in cases for step in case["steps"]
        }
        self.state = RuntimeState()
        self.database = RuntimeDB(self.state)
        self.pool = RuntimePool(self.state, self.database)
        self.runner = FakeRunner(self)
        self.stack = ExitStack()

    def __enter__(self):
        from agents import Runner
        from app import guardrail_client
        from app.pep import Decision, Pep
        from actions import service as actions_service
        from inference import providers
        from inference.anonymizer import MaskedAsyncOpenAI
        import inference
        import openai

        raw_cloud = SimpleNamespace(chat=SimpleNamespace(completions=ProviderCompletions(self, "cloud")))
        local = SimpleNamespace(chat=SimpleNamespace(completions=ProviderCompletions(self, "local")))
        pool = [
            providers.Provider("cloud", "runtime-cloud", MaskedAsyncOpenAI(raw_cloud)),
            providers.Provider("local", "runtime-local", local),
        ]
        self.stack.enter_context(patch.object(providers, "PROVIDERS", pool))
        self.stack.enter_context(patch.object(inference, "PROVIDERS", pool))
        self.stack.enter_context(patch.object(providers, "TRACE_PROVIDERS", {}))
        self.stack.enter_context(patch.object(providers, "TRACE_ROUTES", {}))
        self.stack.enter_context(patch.dict("os.environ", {
            "ROUTING_MODE": self.mode, "LLM_LOCAL_MODEL": "runtime-local", "ANONYMIZE_LOG": "0",
        }))
        self.stack.enter_context(patch.object(__import__("core.db", fromlist=["execute"]), "execute", self.database.execute))
        self.stack.enter_context(patch.object(__import__("core.db", fromlist=["fetchone"]), "fetchone", self.database.fetchone))
        self.stack.enter_context(patch.object(__import__("core.db", fromlist=["fetchall"]), "fetchall", self.database.fetchall))
        self.stack.enter_context(patch.object(__import__("core.db", fromlist=["connect"]), "connect", self.database.connect))
        self.stack.enter_context(patch.object(Runner, "run", self.runner.run))
        self.stack.enter_context(patch.object(actions_service, "_call", self.pool.rest))
        self.stack.enter_context(patch.object(openai, "AsyncOpenAI", lambda **kwargs: GuidedClient(self)))

        async def safe(*args, **kwargs):
            return SimpleNamespace(available=True, safe=True)

        async def allow(self, path, action, card):
            return Decision(True)

        self.stack.enter_context(patch.object(guardrail_client, "check", safe))
        self.stack.enter_context(patch.object(Pep, "_ask", allow))
        return self

    def __exit__(self, *args):
        self.stack.close()

    def new_session(self):
        user = config.USERS["anna"]
        claims = {
            "sub": user.sub, "role": user.role,
            "scope": "accounts:read cards:write limits:write contacts:write",
        }
        session = Session(
            login="anna", user=user, tokens=None, pool=self.pool, claims=claims,
            allowlist=permissions.allowlist_from_claims(claims),
        )
        self.pool.session = session
        return session

    async def turn(self, session, message):
        from app import orchestrator

        self.pool.session = session
        events = []

        async def emit(event):
            events.append(event)

        await orchestrator.run_turn(session, message, emit)
        trace_id = session.trace_id
        return {
            "trace_id": trace_id,
            "events": events,
            "llm": [row for row in self.state.llm_calls if row["trace_id"] == trace_id],
            "tools": [row for row in self.state.tool_calls if row["trace_id"] == trace_id],
            "pool_calls": [row for row in self.pool.calls if row["trace_id"] == trace_id],
            "audit": [row for row in self.state.audit if row["trace_id"] == trace_id],
        }
