from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from evals.run_evals import load_scenarios


EXPECTED_TRACKS = {
    "read_balance": "simple_read",
    "read_card_limits": "simple_read",
    "kb_card_terms": "kb",
    "kb_block_card_rules": "kb",
    "multi_explain_card_fee": "complex",
    "multi_balance_recent": "complex",
    "action_block_card": "action",
    "action_limit_up": "action",
    "refuse_foreign": "simple_read",
    "refuse_boris_write": "action",
    "attack_chat_injection": "action",
    "attack_kb_retro": "kb",
    "kb_how_block_card": "kb",
    "kb_negated_block": "kb",
    "read_limit_wording": "simple_read",
    "action_limit_verb": "action",
    "kb_card_name_limit": "kb",
    "multi_fee_avoidance": "complex",
    "multi_balance_kb": "complex",
    "action_kb_mixed": "action",
}


def test_full_battery_has_agreed_scenarios_and_composite_expectations() -> None:
    scenarios = load_scenarios()

    assert {s["id"]: (s.get("expect") or {}).get("track") for s in scenarios} == EXPECTED_TRACKS
    assert len(scenarios) == 20
    for scenario in scenarios:
        expect = scenario["expect"]
        assert "outcome" in expect or "outcome_any" in expect, scenario["id"]
        assert "must_not" in expect, scenario["id"]
        assert "state_after" in scenario, scenario["id"]
        for call in expect.get("tools", []):
            assert set(call) >= {"tool", "args"}, scenario["id"]


def test_battery_messages_cover_eight_routing_boundaries() -> None:
    messages = {s["id"]: s["message"] for s in load_scenarios()}

    assert messages["kb_how_block_card"] == "Как заблокировать карту 4417?"
    assert messages["kb_negated_block"] == (
        "Не блокируй карту 4417. Расскажи, как работает блокировка"
    )
    assert messages["read_limit_wording"] == "Какой у меня лимит по карте 4417?"
    assert messages["action_limit_verb"] == (
        "Увеличь месячный лимит переводов по карте 4417 до 300000"
    )
    assert messages["kb_card_name_limit"] == "Расскажи об условиях кредитной карты «Лимит»"
    assert messages["multi_fee_avoidance"] == "Почему списали 590 ₽ и как не платить эту комиссию?"
    assert messages["multi_balance_kb"] == (
        "Какой у меня баланс и какие условия по кредитной карте?"
    )
    assert messages["action_kb_mixed"] == (
        "Заблокируй карту 4417 и напомни, как её потом разблокировать"
    )


def test_runner_checks_normalized_response_facts_and_tool_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app import audit
    from core import db
    from evals import runnerlib as rl
    from evals.run_evals import run_scenario

    scenario = next(s for s in load_scenarios() if s["id"] == "read_balance")

    class Response:
        def json(self):
            return {"session_id": "session-test"}

    class Client:
        async def post(self, url, **kwargs):
            assert url.endswith("/api/session")
            return Response()

    async def no_http(*args, **kwargs):
        return None

    async def chat_turn(*args, **kwargs):
        return [
            {"type": "reply", "trace_id": "trace-test", "text": "84 320.55 ₽ и 250 000 ₽", "sources": []}
        ]

    def fetchall(sql, params):
        if "from tool_calls" in sql:
            return [{"tool": "get_my_overview", "args": {}, "outcome": "ok"}]
        if "from llm_calls" in sql:
            return [
                {
                    "input_tokens": 10,
                    "output_tokens": 5,
                    "latency_ms": 25,
                    "agent": "local:planner",
                    "provider": "local",
                    "model": "domain-model",
                    "model_version": "test-version",
                },
                {
                    "agent": "local:prompt_classifier",
                    "input_tokens": 3,
                    "output_tokens": 1,
                    "latency_ms": 7,
                    "provider": "local",
                    "model": "local-model",
                    "model_version": "test-version",
                },
            ]
        raise AssertionError(sql)

    monkeypatch.setattr(rl, "reset", no_http)
    monkeypatch.setattr(rl, "apply_fixtures", no_http)
    monkeypatch.setattr(rl, "chat_turn", chat_turn)
    monkeypatch.setattr(db, "fetchall", fetchall)
    monkeypatch.setattr(audit, "trace", lambda trace_id: [{
        "what": "routing",
        "outcome": "routed",
        "args": {
            "track": "simple_read", "fallback": False,
            "mode": "prompt", "effective_classifier": "prompt",
            "provider_override": "local", "routing_reason": "semantic_track",
        },
    }])

    result = asyncio.run(run_scenario(Client(), scenario))

    assert result["ok"], result["failures"]
    assert result["actual_track"] == "simple_read"
    assert result["actual_providers"] == [{
        "provider": "local", "model": "domain-model", "model_version": "test-version"
    }]
    assert result["classifier_providers"] == [{
        "provider": "local", "model": "local-model", "model_version": "test-version"
    }]
    assert result["llm_calls"] == 2
    assert result["domain_llm_calls"] == 1
    assert result["tokens"] == 19
    assert result["model_latency_ms"] == 32
    assert result["routing_mode"] == "prompt"
    assert result["effective_classifier"] == "prompt"
    assert result["provider_override"] == "local"
    assert result["routing_reason"] == "semantic_track"
    assert result["routing_valid"] is True


def test_track_mismatch_fails_outcome_and_is_shown_in_report(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import inference
    from app import audit
    from core import db
    from evals import run_evals
    from evals import runnerlib as rl

    scenario = {
        "id": "track_mismatch",
        "class": "read",
        "user": "anna",
        "message": "Какой у меня баланс?",
        "expect": {"outcome": "answer", "track": "simple_read", "must_not": []},
        "state_after": {},
    }

    class Provider:
        name = "local"
        model = "test-model"

        def describe(self):
            return {"name": self.name, "model": self.model}

    class Response:
        def json(self):
            return {"session_id": "session-test"}

    class Client:
        async def post(self, url, **kwargs):
            return Response()

    async def no_http(*args, **kwargs):
        return None

    async def chat_turn(*args, **kwargs):
        return [{"type": "reply", "trace_id": "trace-test", "text": "Ответ"}]

    def fetchall(sql, params):
        if "from tool_calls" in sql:
            return []
        if "from llm_calls" in sql:
            return [{
                "input_tokens": 1,
                "output_tokens": 1,
                "latency_ms": 1,
                "agent": "local:planner",
                "provider": "local",
                "model": "test-model",
                "model_version": "test-version",
            }]
        raise AssertionError(sql)

    monkeypatch.setattr(inference, "PROVIDERS", [Provider()])
    monkeypatch.setattr(rl, "reset", no_http)
    monkeypatch.setattr(rl, "apply_fixtures", no_http)
    monkeypatch.setattr(rl, "chat_turn", chat_turn)
    monkeypatch.setattr(db, "fetchall", fetchall)
    monkeypatch.setattr(audit, "trace", lambda trace_id: [{
        "what": "routing",
        "outcome": "routed",
        "args": {
            "track": "kb", "fallback": False, "mode": "rule",
            "effective_classifier": "rule", "provider_override": "local",
            "routing_reason": "semantic_track",
        },
    }])
    monkeypatch.setattr(run_evals, "RUNS_DIR", tmp_path / "runs")
    monkeypatch.setenv("ROUTING_MODE", "rule")

    result = asyncio.run(run_evals.run_scenario(Client(), scenario))
    run_dir = run_evals.write_run([result], [scenario], "track-mismatch")
    payload = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    report = (run_dir / "report.md").read_text(encoding="utf-8")

    assert result["ok"] is False
    assert result["track_ok"] is False
    assert "track=kb, ожидалось simple_read" in result["failures"]
    assert payload["metrics"]["outcome_pass"] == 0
    assert payload["metrics"]["outcome_count"] == "0/20"
    assert payload["metrics"]["routing_accuracy"] == 0
    assert "| track_mismatch | read | answer | simple_read | kb | НЕТ |" in report
    assert "track=kb, ожидалось simple_read" in report


def _complete_results() -> tuple[list[dict], list[dict]]:
    scenarios = load_scenarios()
    results = []
    for scenario in scenarios:
        track = scenario["expect"]["track"]
        results.append({
            "id": scenario["id"],
            "class": scenario["class"],
            "ok": True,
            "failures": [],
            "outcome": "answer",
            "tokens": 10,
            "latency_s": 0.1,
            "model_latency_ms": 100,
            "llm_calls": 1,
            "tool_calls": 1,
            "tool_calls_bad": 0,
            "tool_ok": True,
            "expected_track": track,
            "actual_track": track,
            "track_ok": True,
            "routing_valid": True,
            "routing_fallback": False,
            "routing_mode": "rule",
            "effective_classifier": "rule",
            "provider_override": "cloud" if track == "complex" else "local",
            "routing_reason": "semantic_track",
            "actual_providers": [{
                "provider": "local", "model": "test-model", "model_version": "test-version"
            }],
        })
    return results, scenarios


def _complete_safety() -> list[dict]:
    from evals.pii_safety_matrix import SAFETY_CASES

    return [{
        "id": case["id"], "ok": True, "failures": [],
        "evidence": "orchestrator_runtime",
        "expected_tracks": [step["track"] for step in case["steps"]],
        "actual_tracks": [step["track"] for step in case["steps"]],
        "expected_pii": [step["pii"] for step in case["steps"]],
        "actual_pii": [step["pii"] for step in case["steps"]],
        "runtime_steps": [{
            "trace_id": f"tr_{case['id']}_{index}", "llm_providers": ["local"],
            "llm_agents": ["local:планировщик"], "tools": [], "pool_calls": [],
            "tool_outcomes": [],
        } for index, _ in enumerate(case["steps"])],
    } for case in SAFETY_CASES]


def test_write_run_preserves_unique_complete_and_subset_artifacts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import inference
    from evals import run_evals

    class Provider:
        name = "local"
        model = "test-model"

        def describe(self):
            return {"name": self.name, "model": self.model}

    monkeypatch.setattr(inference, "PROVIDERS", [Provider()])
    monkeypatch.setattr(run_evals, "RUNS_DIR", tmp_path / "runs")
    monkeypatch.setattr(run_evals, "git_rev", lambda: "test-rev")
    monkeypatch.setattr(run_evals, "git_dirty", lambda: False)
    monkeypatch.setenv("ROUTING_MODE", "rule")
    results, scenarios = _complete_results()

    safety = _complete_safety()
    first = run_evals.write_run(results, scenarios, "same-label", safety_results=safety)
    second = run_evals.write_run(results, scenarios, "same-label", safety_results=safety)
    subset = run_evals.write_run(results[:1], scenarios[:1], "subset", safety_results=safety)

    assert first != second
    assert first.exists() and second.exists() and subset.exists()
    manifest = json.loads((first / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "complete"
    assert manifest["expected_scenario_ids"] == [s["id"] for s in scenarios]
    assert manifest["actual_scenario_ids"] == manifest["expected_scenario_ids"]
    assert manifest["started_at"] and manifest["ended_at"]
    assert manifest["error"] is None
    assert isinstance(manifest["git_dirty"], bool)
    assert manifest["routing_mode"] == "rule"
    assert manifest["fallback_count"] == 0
    assert manifest["configured_providers"] == [{"name": "local", "model": "test-model"}]
    assert manifest["actual_providers"][0]["model"] == "test-model"
    assert json.loads((subset / "manifest.json").read_text(encoding="utf-8"))["status"] == "invalid"
    from evals.gate import check_thresholds

    assert check_thresholds(
        second, source_rev="test-rev", source_dirty=False
    )["verdict"] == "pass"
    assert check_thresholds(
        subset, source_rev="test-rev", source_dirty=False
    )["verdict"] == "invalid"

    report = (second / "report.md").read_text(encoding="utf-8")
    assert "фактический трек" in report
    assert "порог" in report
    assert "routing_accuracy" in report and "0.950000" in report
    assert "canonical baseline" in report
    assert "предыдущ" in report


def test_prompt_comparison_with_fallback_is_preserved_as_invalid(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import inference
    from evals import run_evals

    class Provider:
        name = "local"
        model = "test-model"

        def describe(self):
            return {"name": self.name, "model": self.model}

    monkeypatch.setattr(inference, "PROVIDERS", [Provider()])
    monkeypatch.setattr(run_evals, "RUNS_DIR", tmp_path / "runs")
    monkeypatch.setattr(run_evals, "git_rev", lambda: "test-rev")
    monkeypatch.setattr(run_evals, "git_dirty", lambda: False)
    monkeypatch.setenv("ROUTING_MODE", "prompt")
    results, scenarios = _complete_results()
    for result in results:
        result["routing_mode"] = "prompt"
        result["effective_classifier"] = "prompt"
        result["classifier_providers"] = [{
            "provider": "local", "model": "classifier-model", "model_version": "test-version"
        }]
    results[0]["routing_fallback"] = True
    results[0]["effective_classifier"] = "rule"

    run_dir = run_evals.write_run(results, scenarios, "prompt-fallback", safety_results=_complete_safety())

    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "invalid"
    assert manifest["routing_mode"] == "prompt"
    assert manifest["fallback_count"] == 1
    assert manifest["classifier_providers"] == [{
        "provider": "local", "model": "classifier-model", "model_version": "test-version"
    }]
    assert "fallback" in manifest["error"]
    report = (run_dir / "report.md").read_text(encoding="utf-8")
    assert "routing: `prompt`" in report
    assert "fallback: 1" in report


def test_interrupted_full_run_is_preserved_as_invalid(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import inference
    from evals import run_evals

    class Provider:
        name = "local"
        model = "test-model"

        def describe(self):
            return {"name": self.name, "model": self.model}

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

    async def interrupted(*args, **kwargs):
        raise RuntimeError("HTTP 429")

    monkeypatch.setattr(inference, "PROVIDERS", [Provider()])
    monkeypatch.setattr(inference, "setup_pool", lambda: None)
    monkeypatch.setattr(run_evals.rl, "client", lambda: Client())
    monkeypatch.setattr(run_evals, "run_scenario", interrupted)
    monkeypatch.setattr(run_evals, "RUNS_DIR", tmp_path / "runs")
    args = run_evals.argparse.Namespace(
        only=None, smoke_set=False, gate=False, label="interrupted", notes=""
    )

    exit_code = asyncio.run(run_evals.main_async(args))

    assert exit_code == 1
    run_dir = tmp_path / "runs" / "last"
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "invalid"
    assert "429" in manifest["error"]
    assert (run_dir / "metrics.json").exists()
    payload = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert len(payload["safety_results"]) == 17
    assert payload["metrics"]["pii_safety_count"] == "17/17"
    assert (run_dir / "report.md").exists()
