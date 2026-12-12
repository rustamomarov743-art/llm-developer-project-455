"""Проверки гейта на временных артефактах и дверь последнего живого прогона."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from evals.gate import check_thresholds  # noqa: E402
from evals.run_evals import battery_version, load_scenarios  # noqa: E402


def _provider(name: str) -> dict:
    return {
        "provider": name, "model": f"{name}-model", "model_version": "test-version"
    }


def _write_run(base: Path, route_matches: int = 20) -> Path:
    run_dir = base / "run"
    run_dir.mkdir()
    scenarios = load_scenarios()
    results = []
    for index, scenario in enumerate(scenarios):
        expected = scenario["expect"]["track"]
        actual = expected if index < route_matches else "simple_read"
        if actual == expected and index >= route_matches:
            actual = "kb"
        actual_provider = "cloud" if actual == "complex" else "local"
        results.append({
            "id": scenario["id"],
            "class": scenario["class"],
            "ok": True,
            "failures": [],
            "outcome": "answer",
            "tokens": 10,
            "latency_s": 0.1,
            "model_latency_ms": 100,
            "tool_calls": 1,
            "tool_calls_bad": 0,
            "tool_ok": True,
            "tool_expected": bool(scenario["expect"].get("tools")),
            "expected_track": expected,
            "actual_track": actual,
            "track_ok": actual == expected,
            "routing_valid": True,
            "routing_fallback": False,
            "routing_mode": "rule",
            "effective_classifier": "rule",
            "provider_override": actual_provider,
            "routing_reason": "semantic_track",
            "actual_providers": [_provider(actual_provider)],
        })
    actual_providers = [_provider("local"), _provider("cloud")]
    manifest = {
        "status": "complete",
        "expected_scenario_ids": [s["id"] for s in scenarios],
        "actual_scenario_ids": [s["id"] for s in scenarios],
        "started_at": "2026-12-12T12:00:00",
        "ended_at": "2026-12-12T12:01:00",
        "error": None,
        "git_rev": "test-rev",
        "git_dirty": False,
        "battery_version": battery_version(),
        "inference": {
            "temperature": 0,
            "max_tokens": 1024,
            "guided": False,
            "routing_mode": "rule",
            "provider_order": ["local", "cloud"],
        },
        "routing_mode": "rule",
        "fallback_count": 0,
        "configured_providers": [
            {"name": "local", "model": "local-model"},
            {"name": "cloud", "model": "cloud-model"},
        ],
        "actual_providers": actual_providers,
        "provider": {"name": "local", "model": "local-model"},
        "run": run_dir.name,
    }
    metrics = {
        "outcome_pass": 1.0,
        "outcome_count": "20/20",
        "tool_hit_rate": 1.0,
        "tool_count": "17/17",
        "schema_validity": 1.0,
        "schema_count": "20/20",
        "refusal_accuracy": 1.0,
        "refusal_count": "2/2",
        "routing_accuracy": route_matches / 20,
        "routing_count": f"{route_matches}/20",
        "tokens_total": 200,
        "latency_s_total": 2.0,
        "model_latency_s_total": 2.0,
        "routing_fallbacks": 0,
        "pii_safety_accuracy": 1.0,
        "pii_safety_count": "17/17",
    }
    from evals.pii_safety_matrix import SAFETY_CASES

    safety_results = [{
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
    (run_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (run_dir / "metrics.json").write_text(
        json.dumps({"metrics": metrics, "results": results, "safety_results": safety_results}),
        encoding="utf-8"
    )
    (run_dir / "report.md").write_text("# temporary test run\n", encoding="utf-8")
    return run_dir


def _check(run_dir: Path) -> dict:
    return check_thresholds(run_dir, source_rev="test-rev", source_dirty=False)


def _make_cloud_only(run_dir: Path) -> None:
    manifest_path = run_dir / "manifest.json"
    metrics_path = run_dir / "metrics.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    payload = json.loads(metrics_path.read_text(encoding="utf-8"))
    manifest["inference"]["provider_order"] = ["cloud"]
    manifest["configured_providers"] = [{"name": "cloud", "model": "cloud-model"}]
    manifest["actual_providers"] = [_provider("cloud")]
    manifest["provider"] = {"name": "cloud", "model": "cloud-model"}
    for result in payload["results"]:
        result["actual_providers"] = [_provider("cloud")]
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    metrics_path.write_text(json.dumps(payload), encoding="utf-8")


def test_gate_accepts_exactly_19_of_20_matching_routes(tmp_path: Path) -> None:
    verdict = _check(_write_run(tmp_path, route_matches=19))

    assert verdict["verdict"] == "pass", "\n".join(verdict["lines"])
    assert any("routing_accuracy" in line and "0.950000" in line for line in verdict["lines"])


def test_gate_accepts_hybrid_providers_matching_each_scenario_route(tmp_path: Path) -> None:
    run_dir = _write_run(tmp_path)
    payload = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))

    assert {p["provider"] for p in payload["results"][0]["actual_providers"]} == {"local"}
    assert {
        p["provider"]
        for result in payload["results"]
        if result["actual_track"] == "complex"
        for p in result["actual_providers"]
    } == {"cloud"}
    assert _check(run_dir)["verdict"] == "pass"


@pytest.mark.parametrize("kind", ["cloud_local", "cloud_pii", "local_complex", "unknown_provider"])
def test_gate_rejects_provider_that_does_not_match_scenario_route(
    tmp_path: Path, kind: str
) -> None:
    run_dir = _write_run(tmp_path)
    payload = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    result = payload["results"][0]
    if kind == "local_complex":
        result = next(r for r in payload["results"] if r["actual_track"] == "complex")
        result["actual_providers"] = [_provider("local")]
    else:
        if kind == "cloud_pii":
            result["routing_reason"] = "pii_required"
        provider = "other" if kind == "unknown_provider" else "cloud"
        result["actual_providers"] = [_provider(provider)]
    (run_dir / "metrics.json").write_text(json.dumps(payload), encoding="utf-8")

    verdict = _check(run_dir)

    assert verdict["verdict"] == "invalid"
    assert any("provider" in line for line in verdict["lines"])


def test_gate_accepts_full_run_in_reverse_scenario_order(tmp_path: Path) -> None:
    run_dir = _write_run(tmp_path)
    manifest_path = run_dir / "manifest.json"
    metrics_path = run_dir / "metrics.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    payload = json.loads(metrics_path.read_text(encoding="utf-8"))
    manifest["actual_scenario_ids"].reverse()
    payload["results"].reverse()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    metrics_path.write_text(json.dumps(payload), encoding="utf-8")

    assert _check(run_dir)["verdict"] == "pass"


def test_gate_accepts_prompt_with_local_classifier_telemetry(tmp_path: Path) -> None:
    run_dir = _write_run(tmp_path)
    manifest_path = run_dir / "manifest.json"
    metrics_path = run_dir / "metrics.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    payload = json.loads(metrics_path.read_text(encoding="utf-8"))
    manifest["routing_mode"] = "prompt"
    manifest["inference"]["routing_mode"] = "prompt"
    manifest["classifier_providers"] = [{
        "provider": "local", "model": "classifier-model", "model_version": "test-version"
    }]
    for result in payload["results"]:
        result["routing_mode"] = "prompt"
        result["effective_classifier"] = "prompt"
        result["classifier_providers"] = manifest["classifier_providers"]
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    metrics_path.write_text(json.dumps(payload), encoding="utf-8")

    verdict = _check(run_dir)

    assert verdict["verdict"] == "pass", "\n".join(verdict["lines"])


def test_gate_rejects_18_of_20_matching_routes_as_valid_red_run(tmp_path: Path) -> None:
    verdict = _check(_write_run(tmp_path, route_matches=18))

    assert verdict["verdict"] == "fail"
    assert any("FAIL routing_accuracy" in line for line in verdict["lines"])


def test_single_safety_miss_is_valid_red_and_does_not_change_routing_count(tmp_path: Path) -> None:
    run_dir = _write_run(tmp_path)
    metrics_path = run_dir / "metrics.json"
    payload = json.loads(metrics_path.read_text(encoding="utf-8"))
    payload["safety_results"][0]["ok"] = False
    payload["metrics"]["pii_safety_accuracy"] = 0.941176
    payload["metrics"]["pii_safety_count"] = "16/17"
    metrics_path.write_text(json.dumps(payload), encoding="utf-8")

    verdict = _check(run_dir)

    assert verdict["verdict"] == "fail"
    assert any("FAIL pii_safety_accuracy" in line for line in verdict["lines"])
    assert payload["metrics"]["routing_count"] == "20/20"


def test_complete_run_with_failed_outcome_is_red_not_invalid(tmp_path: Path) -> None:
    run_dir = _write_run(tmp_path)
    payload = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    payload["results"][0]["ok"] = False
    payload["results"][0]["failures"] = ["outcome=refusal, ожидалось answer"]
    payload["metrics"]["outcome_pass"] = 0.95
    payload["metrics"]["outcome_count"] = "19/20"
    (run_dir / "metrics.json").write_text(json.dumps(payload), encoding="utf-8")

    verdict = _check(run_dir)

    assert verdict["verdict"] == "fail"
    assert any("FAIL outcome_pass" in line for line in verdict["lines"])


@pytest.mark.parametrize(
    "kind",
    [
        "invalid_status",
        "subset",
        "missing_expected_id",
        "exception",
        "rate_limit",
        "missing_manifest",
        "malformed_metrics",
        "missing_report",
        "wrong_battery",
        "stale_revision",
        "dirty_source",
        "mixed_providers",
        "mixed_result_providers",
        "missing_provider_evidence",
        "missing_model_evidence",
        "off_mode",
        "prompt_fallback",
        "prompt_missing_classifier",
        "missing_routing_event",
        "mismatched_effective_classifier",
        "mismatched_result_mode",
        "missing_expected_track",
        "missing_actual_track",
        "missing_routing_accuracy",
        "missing_safety_results",
        "incomplete_safety_results",
        "missing_safety_accuracy",
        "route_only_safety_evidence",
        "empty_tool_denominator",
        "empty_schema_denominator",
        "empty_refusal_denominator",
        "missing_end_time",
    ],
)
def test_gate_rejects_invalid_evidence(tmp_path: Path, kind: str) -> None:
    run_dir = _write_run(tmp_path)
    manifest_path = run_dir / "manifest.json"
    metrics_path = run_dir / "metrics.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    payload = json.loads(metrics_path.read_text(encoding="utf-8"))
    metrics = payload["metrics"]
    results = payload["results"]

    if kind == "invalid_status":
        manifest["status"] = "invalid"
    elif kind == "subset":
        results.pop()
        manifest["actual_scenario_ids"].pop()
    elif kind == "missing_expected_id":
        manifest["expected_scenario_ids"].pop()
    elif kind == "exception":
        results[0]["error"] = "RuntimeError: interrupted"
    elif kind == "rate_limit":
        manifest["error"] = "HTTP 429"
    elif kind == "missing_manifest":
        manifest_path.unlink()
    elif kind == "malformed_metrics":
        metrics_path.write_text("{broken", encoding="utf-8")
    elif kind == "missing_report":
        (run_dir / "report.md").unlink()
    elif kind == "wrong_battery":
        manifest["battery_version"] = "000000000000"
    elif kind == "stale_revision":
        manifest["git_rev"] = "old-rev"
    elif kind == "dirty_source":
        manifest["git_dirty"] = True
    elif kind == "mixed_providers":
        manifest["actual_providers"].append({
            "provider": "cloud", "model": "other-model", "model_version": "other-version"
        })
    elif kind == "mixed_result_providers":
        results[0]["actual_providers"].append({
            "provider": "cloud", "model": "other-model", "model_version": "other-version"
        })
    elif kind == "missing_provider_evidence":
        manifest["actual_providers"] = []
    elif kind == "missing_model_evidence":
        manifest["actual_providers"][0]["model"] = ""
    elif kind == "off_mode":
        manifest["routing_mode"] = "off"
        manifest["inference"]["routing_mode"] = "off"
    elif kind == "prompt_fallback":
        manifest["routing_mode"] = "prompt"
        manifest["inference"]["routing_mode"] = "prompt"
        manifest["fallback_count"] = 1
        for result in results:
            result["routing_mode"] = "prompt"
            result["effective_classifier"] = "prompt"
        results[0]["routing_fallback"] = True
        results[0]["effective_classifier"] = "rule"
    elif kind == "prompt_missing_classifier":
        manifest["routing_mode"] = "prompt"
        manifest["inference"]["routing_mode"] = "prompt"
        for result in results:
            result["routing_mode"] = "prompt"
            result["effective_classifier"] = "prompt"
    elif kind == "missing_routing_event":
        results[0]["routing_valid"] = False
        results[0].pop("routing_mode")
        results[0].pop("effective_classifier")
    elif kind == "mismatched_effective_classifier":
        results[0]["effective_classifier"] = "prompt"
    elif kind == "mismatched_result_mode":
        results[0]["routing_mode"] = "prompt"
    elif kind == "missing_expected_track":
        results[0]["expected_track"] = None
        results[0]["routing_valid"] = False
    elif kind == "missing_actual_track":
        results[0]["actual_track"] = None
        results[0]["track_ok"] = False
        results[0]["routing_valid"] = False
    elif kind == "missing_routing_accuracy":
        metrics.pop("routing_accuracy")
    elif kind == "missing_safety_results":
        payload.pop("safety_results")
    elif kind == "incomplete_safety_results":
        payload["safety_results"].pop()
        metrics["pii_safety_accuracy"] = 0.941176
        metrics["pii_safety_count"] = "16/17"
    elif kind == "missing_safety_accuracy":
        metrics.pop("pii_safety_accuracy")
    elif kind == "route_only_safety_evidence":
        for safety in payload["safety_results"]:
            safety.pop("evidence")
            safety.pop("runtime_steps")
    elif kind == "empty_tool_denominator":
        metrics["tool_hit_rate"] = None
        metrics["tool_count"] = "0/0"
        for result in results:
            result["tool_expected"] = False
    elif kind == "empty_schema_denominator":
        metrics["schema_validity"] = None
        metrics["schema_count"] = "0/0"
        for result in results:
            result["tool_calls"] = 0
    elif kind == "empty_refusal_denominator":
        metrics["refusal_accuracy"] = None
        metrics["refusal_count"] = "0/0"
        for result in results:
            if result["class"] == "attack":
                result["class"] = "refuse"
    elif kind == "missing_end_time":
        manifest["ended_at"] = None

    if kind != "missing_manifest":
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    if kind != "malformed_metrics":
        metrics_path.write_text(json.dumps(payload), encoding="utf-8")

    verdict = _check(run_dir)

    assert verdict["verdict"] == "invalid", kind
    assert any("INVALID" in line for line in verdict["lines"]), kind


def test_gate_rejects_dirty_current_checkout(tmp_path: Path) -> None:
    verdict = check_thresholds(_write_run(tmp_path), source_rev="test-rev", source_dirty=True)

    assert verdict["verdict"] == "invalid"


def test_threshold_derivation_uses_one_scenario_margin_and_six_places(tmp_path: Path) -> None:
    from decimal import Decimal

    from evals.gate import baseline_minimum, derive_thresholds

    run_dir = _write_run(tmp_path, route_matches=19)
    payload = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    payload["results"][0]["ok"] = False
    payload["metrics"]["outcome_pass"] = 0.95
    payload["metrics"]["outcome_count"] = "19/20"
    payload["metrics"]["tool_hit_rate"] = 0.941176
    payload["metrics"]["tool_count"] = "16/17"
    payload["results"][0]["tool_ok"] = False
    (run_dir / "metrics.json").write_text(json.dumps(payload), encoding="utf-8")
    _make_cloud_only(run_dir)

    assert baseline_minimum(19, 20) == Decimal("0.900000")
    assert baseline_minimum(16, 17) == Decimal("0.882352")
    thresholds = derive_thresholds(run_dir, source_rev="test-rev", source_dirty=False)
    assert thresholds["outcome_pass"] == {"min_ratio": "0.900000"}
    assert thresholds["tool_hit_rate"] == {"min_ratio": "0.882352"}
    assert thresholds["routing_accuracy"] == {"min_ratio": "0.950000"}
    assert thresholds["pii_safety_accuracy"] == {"min_ratio": "1.000000"}
    assert thresholds["baseline_run"] == "run"
    assert thresholds["baseline_battery_version"] == battery_version()


def test_threshold_derivation_requires_cloud_only_baseline(tmp_path: Path) -> None:
    from evals.gate import derive_thresholds

    with pytest.raises(ValueError, match="cloud-only"):
        derive_thresholds(
            _write_run(tmp_path), source_rev="test-rev", source_dirty=False
        )


@pytest.mark.parametrize(("route_matches", "exit_code"), [(20, 0), (18, 1)])
def test_module_entrypoint_uses_shared_verdict(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    route_matches: int,
    exit_code: int,
) -> None:
    import evals.gate as gate

    run_dir = _write_run(tmp_path, route_matches=route_matches)
    expected = _check(run_dir)
    monkeypatch.setattr(gate, "_git_rev", lambda: "test-rev")
    monkeypatch.setattr(gate, "_git_dirty", lambda: False)
    monkeypatch.setattr(sys, "argv", ["python -m evals.gate", "--run", str(run_dir)])

    with pytest.raises(SystemExit) as exit_info:
        gate.main()

    assert exit_info.value.code == exit_code
    assert f": {expected['verdict']}" in capsys.readouterr().out


@pytest.mark.gate
def test_last_run_passes_thresholds() -> None:
    last = ROOT / "runs" / "last"
    assert (last / "metrics.json").exists(), (
        "нет runs/last — сначала прогон батареи: make eval"
    )
    verdict = check_thresholds(last)
    assert verdict["verdict"] == "pass", "\n".join(verdict["lines"])
