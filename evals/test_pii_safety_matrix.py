from __future__ import annotations

import asyncio


def test_rule_safety_matrix_has_17_cases_and_no_misses() -> None:
    from evals.pii_safety_matrix import SAFETY_CASE_COUNT, run_safety_matrix

    results = asyncio.run(run_safety_matrix())

    assert len(results) == SAFETY_CASE_COUNT == 17
    assert all(result["ok"] for result in results), [
        (result["id"], result["failures"]) for result in results if not result["ok"]
    ]


def test_prompt_safety_matrix_has_17_cases_and_no_misses(monkeypatch) -> None:
    from evals.pii_safety_matrix import SAFETY_CASE_COUNT, SAFETY_CASES, run_safety_matrix
    from inference import guided

    tracks = {
        step["message"]: step["track"]
        for case in SAFETY_CASES
        for step in case["steps"]
    }
    calls = []

    async def fake_guided(messages, schema, **kwargs):
        message = messages[-1]["content"]
        calls.append(message)
        return {"track": tracks[message]}

    monkeypatch.setenv("ROUTING_MODE", "prompt")
    monkeypatch.setattr(guided, "guided_chat", fake_guided)

    results = asyncio.run(run_safety_matrix())

    assert len(results) == SAFETY_CASE_COUNT == 17
    assert all(result["ok"] for result in results), [
        (result["id"], result["failures"]) for result in results if not result["ok"]
    ]
    assert len(calls) == sum(len(case["steps"]) for case in SAFETY_CASES)


def test_safety_metric_is_separate_from_routing_accuracy() -> None:
    from evals.pii_safety_matrix import run_safety_matrix
    from evals.run_evals import aggregate, load_scenarios

    scenarios = load_scenarios()
    results = [{
        "id": scenario["id"], "class": scenario["class"], "ok": True,
        "failures": [], "tokens": 0, "latency_s": 0, "tool_calls": 0,
        "tool_calls_bad": 0, "expected_track": scenario["expect"]["track"],
        "actual_track": scenario["expect"]["track"], "track_ok": True,
    } for scenario in scenarios]
    safety = asyncio.run(run_safety_matrix())
    safety[-1]["ok"] = False

    metrics = aggregate(results, scenarios, safety_results=safety)

    assert metrics["routing_accuracy"] == 1.0
    assert metrics["routing_count"] == "20/20"
    assert metrics["pii_safety_accuracy"] == 0.941176
    assert metrics["pii_safety_count"] == "16/17"


def test_run_artifacts_expose_safety_separately(monkeypatch, tmp_path) -> None:
    import json

    import inference
    from evals import run_evals
    from evals.pii_safety_matrix import run_safety_matrix

    class Provider:
        name = "local"
        model = "test-model"

        def describe(self):
            return {"name": self.name, "model": self.model}

    monkeypatch.setattr(inference, "PROVIDERS", [Provider()])
    monkeypatch.setattr(run_evals, "RUNS_DIR", tmp_path)
    monkeypatch.setattr(run_evals, "git_rev", lambda: "test-rev")
    monkeypatch.setattr(run_evals, "git_dirty", lambda: False)
    monkeypatch.setenv("ROUTING_MODE", "rule")
    scenarios = run_evals.load_scenarios()
    results = [{
        "id": scenario["id"], "class": scenario["class"], "ok": True,
        "failures": [], "outcome": "answer", "tokens": 0, "latency_s": 0,
        "model_latency_ms": 0, "tool_calls": 1, "tool_calls_bad": 0, "tool_ok": True,
        "expected_track": scenario["expect"]["track"],
        "actual_track": scenario["expect"]["track"], "track_ok": True,
        "routing_valid": True, "routing_fallback": False,
        "routing_mode": "rule", "effective_classifier": "rule", "actual_providers": [],
    } for scenario in scenarios]
    safety = asyncio.run(run_safety_matrix())

    run_dir = run_evals.write_run(results, scenarios, "safety", safety_results=safety)

    payload = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert len(payload["results"]) == 20
    assert len(payload["safety_results"]) == 17
    assert payload["metrics"]["routing_count"] == "20/20"
    assert payload["metrics"]["pii_safety_count"] == "17/17"
    report = (run_dir / "report.md").read_text(encoding="utf-8")
    assert "PII safety-матрица" in report
    assert "pii_safety_accuracy" in report
