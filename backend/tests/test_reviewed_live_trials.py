"""Replay the public 2026-12-22 downloads without contacting a provider."""
from decimal import Decimal
from itertools import permutations
import json
from pathlib import Path

import pytest

from scripts.verify_workspace import verify_workspace


SAMPLES = Path(__file__).parent / "fixtures" / "reviewed_live"


def receipts():
    return json.loads((SAMPLES / "receipts.json").read_bytes())


def replay(name):
    ledger = receipts()
    case = ledger["cases"][name]
    result = verify_workspace(SAMPLES / f"{name}.zip", expected_sha256=case["workspace_sha256"])
    assert result["passed"] and result["external_digest_checked"], result
    assert result["task_id"] == case["task_id"]
    assert result["files_checked"] == case["verified_files"]
    assert result["confirmed_model"]["proposal_origin"] == "ai"
    assert result["confirmed_model"]["edited"] is False
    tool = result["tool_call"]
    assert tool["name"] == "run_python_plan" and tool["model"] == ledger["model"]
    assert tool["request_sha256"] == case["tool_request_sha256"]
    call, = [item for item in case["calls"] if item["stage"] == "execute"]
    assert (tool["number"], tool["total_tokens"]) == (call["number"], call["total_tokens"])
    proof, = result["calculations"]
    return proof


def test_water_after_requested_revision():
    proof = replay("flow")
    assert proof["observations"] == 5
    assert proof["outputs"] == {
        "cumulative_water_L": [7, 16, 26, 31],
        "total_water_L": 31,
        "mean_flow_Lps": 3.1,
    }


def test_traffic_table_one_given_calibration():
    proof = replay("traffic")
    assert (proof["observations"], proof["candidate_count"], proof["selected"]) == (60, 58, 30)
    assert proof["parameters"] == pytest.approx({"a": 5, "b": 1.1, "c": -2})
    assert proof["metrics"]["max_abs_residual"] < 1e-10


def test_assignment_against_all_permutations():
    proof = replay("assignment")
    case = receipts()["cases"]["assignment"]
    costs = case["cost_matrix"]["costs"]
    ranked = sorted(
        (sum(costs[i][j] for i, j in enumerate(tasks)), tasks)
        for tasks in permutations(range(4))
    )
    best, tasks = ranked[0]
    assert (proof["feasible_count"], proof["optimal_count"]) == (len(ranked), 1)
    assert best == int(proof["objective"]) == case["objective"] == 265
    assert ranked[1][0] == case["runner_up"] == 276
    assert list(tasks) == case["optimal_tasks"] == [3, 2, 1, 0]
    assert [costs[i][j] for i, j in enumerate(tasks)] == case["individual_costs"]
    assert proof["decisions"] == {
        f"x{i}{j}": int(j == tasks[i]) for i in range(4) for j in range(4)
    }


def test_underdetermined_pumps_stayed_pending():
    case = receipts()["cases"]["ambiguous"]
    hold = case["hold"]
    assert case["status"] == hold["status"] == "pending"
    assert hold["draft"] is None and not hold["ready"] and not hold["confirmed"]
    assert hold["questions"] and not hold["answers"]
    assert hold["exports"] == {"/workspace.zip": 409, "/calculation.md": 409, "/review.md": 409}
    assert "workspace_sha256" not in case and not (SAMPLES / "ambiguous.zip").exists()


def test_recorded_usage_and_estimate():
    ledger = receipts()
    cases = ledger["cases"].values()
    assert len(cases) == 4
    for case in cases:
        assert case["unknown_usage_calls"] == 0
        assert sum(call["total_tokens"] for call in case["calls"]) == case["tokens"]
        assert Decimal(case["conservative_cny"]) == (
            case["tokens"] * Decimal(ledger["rate_cny_per_million"]) / 1_000_000
        )
    assert sum(len(c["calls"]) for c in cases) == 10
    assert sum(c["tokens"] for c in cases) == 21_368
    assert sum(Decimal(c["conservative_cny"]) for c in cases) == Decimal("0.170944")
    assert sum(c.get("verified_files", 0) for c in cases) == 81
