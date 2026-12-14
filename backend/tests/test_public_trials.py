import asyncio
import json
from pathlib import Path

import pytest

from scripts import run_closeout as runner
from scripts.public_trials import CASES


@pytest.mark.parametrize("content", [
    r"D:\private\other-task", "previous run: /home/reader/work",
    {"source_ref": "data/other.xlsx"}, "open .local/runtime_config.json",
    "tests/fixtures/public_cases/reference/pails.json",
])
def test_guard_rejects_private_paths_and_other_sources(content):
    payload = json.dumps(content, ensure_ascii=False)
    with pytest.raises(ValueError, match="outside"):
        runner.validate_request({"max_attempts": 1, "agent_name": "GuidanceDecomposerFacts",
                                 "history": [{"role": "user", "content": payload}]}, allowed_data={"Norris.csv"})


def test_rejects_task_copy_changes_before_the_first_stage(tmp_path, monkeypatch):
    copy = runner.shutil.copy2

    def copy_modified(source, target):
        copy(source, target)
        Path(target).write_text("altered", encoding="utf-8")

    monkeypatch.setattr(runner.shutil, "copy2", copy_modified)
    with pytest.raises(ValueError, match="copied task"):
        runner.prepare_run(CASES / "pails/case.json", tmp_path / "run")


@pytest.mark.parametrize("name", ["pails", "norris", "cutting"])
def test_frozen_case_only_prepares_public_inputs(tmp_path, name):
    spec = CASES / name / "case.json"
    case = runner.validate_case(spec)
    task = runner.prepare_run(spec, tmp_path / "run")
    assert task["source_question_text"] == (spec.parent / "question.txt").read_text(encoding="utf-8").strip()
    assert "861" not in task["source_question_text"] and "SAMPLE OUTPUT" not in task["source_question_text"]
    assert {p.name for p in (tmp_path / "run/data").glob("*")} == ({"Norris.csv"} if name == "norris" else set())
    assert case["budget"] == dict(model="deepseek-flash", endpoint="https://api.deepseek.com",
                                  max_calls=12, max_total_tokens=250000, max_total_run_seconds=720,
                                  max_runs=1, max_cny=2)


def test_no_alternate_root_can_reset_a_public_trial(tmp_path, monkeypatch):
    from app.services.config_manager import config_manager
    monkeypatch.setattr(config_manager, "get_effective_key", lambda *args: pytest.fail("reached credential lookup"))
    monkeypatch.setattr(runner.sys, "argv", ["runner", "--case", str(CASES / "pails/case.json"),
                                            "--root", str(tmp_path / "new"), "--live"])
    with pytest.raises(ValueError, match="fixed"):
        asyncio.run(runner.main())


def test_previous_case_requires_decision_latched_to_ledger_and_report(tmp_path, monkeypatch):
    from scripts import public_trials as trials
    monkeypatch.setattr(trials, "LIVE", tmp_path)
    monkeypatch.setattr(trials, "CONSUMED", frozenset())
    spec = CASES / "pails/case.json"
    trials.preflight(spec, tmp_path / "pails")
    following = CASES / "norris/case.json"
    root = tmp_path / "pails"
    run = root / "run-01"
    ledger = runner.BudgetLedger(root / "ledger.json", runner.validate_case(spec)["budget"], runner.sha(spec))
    ledger.begin_run(code_sha="abc", repair_evidence=None)
    call = ledger.reserve(history=[], max_tokens=10, agent="test")
    ledger.finish(call, status="returned", usage={"total_tokens": 20})
    ledger.end_run(status="completed", seconds=20)
    runner.save(run / "run_summary.json", {
        **ledger.spend_summary(), "status": "completed", "seconds": 20, "run": 1,
        "persistent_config_unchanged": True, "code_unchanged": True, "task_unchanged": True,
        "attachments_unchanged": True, "credential_scan_passed": True,
    })
    report = run / "guidance.md"
    report.write_text("verified", encoding="utf-8")
    with pytest.raises(RuntimeError, match="review"):
        trials.preflight(following, tmp_path / "norris")
    with pytest.raises(RuntimeError, match="used"):
        trials.preflight(spec, root)
    review = {"ledger_sha256": runner.sha(root / "ledger.json"), "report_sha256": runner.sha(report),
              "summary_sha256": runner.sha(run / "run_summary.json"), "decision": "wrong_publication"}
    runner.save(root / "review.json", review)
    with pytest.raises(RuntimeError, match="review"):
        trials.preflight(following, tmp_path / "norris")
    runner.save(root / "review.json", {**review, "decision": "correct"})
    trials.preflight(following, tmp_path / "norris")
    report.write_text("changed", encoding="utf-8")
    with pytest.raises(RuntimeError, match="review"):
        trials.preflight(following, tmp_path / "norris")
    ledger.finish(call, status="failed", usage=None)
    with pytest.raises(RuntimeError, match="unknown token"):
        trials.preflight(following, tmp_path / "norris")


@pytest.mark.parametrize("name", ["pails", "norris", "cutting"])
def test_closed_authorization_remains_consumed_without_private_ledgers(name, tmp_path, monkeypatch):
    from scripts import public_trials as trials
    monkeypatch.setattr(trials, "LIVE", tmp_path)
    with pytest.raises(RuntimeError, match="already used"):
        trials.preflight(CASES / name / "case.json", tmp_path / name)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("name", ["cp_sat", "cars"])
def test_independent_sample_cannot_run_again_without_the_old_ledger(name, tmp_path, monkeypatch):
    from scripts import public_trials as scope

    monkeypatch.setattr(scope, "SAMPLE_LIVE", tmp_path)
    monkeypatch.setattr(scope, "AUTHORIZED_SAMPLES", (name,))
    with pytest.raises(RuntimeError, match="already used"):
        scope.preflight(scope.SAMPLES / name / "case.json", tmp_path / name)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("name,requests,tokens,decision", [
    ("cp_sat", 8, 99635, "correct"), ("cars", 10, 136621, "no_publication"),
])
def test_december_live_sample_receipts_are_costed_but_not_resampled(name, requests, tokens, decision):
    from decimal import Decimal
    import re
    from scripts.public_trials import SAMPLES, SAMPLE_SHA

    file = SAMPLES / name / "live_receipt.json"
    assert runner.sha(file) == {
        "cp_sat": "49bb27b7f539a0c705631ebcd144a04a435c4e84481ca81e50f9043b9f3eb618",
        "cars": "b13995cab05acc83088558dc1d4f7ff4c32ac7d531587312d30b5b3cecf89b34",
    }[name]
    data = json.loads(file.read_bytes())
    assert data["case_id"] == name and data["case_sha256"] == SAMPLE_SHA[name]
    assert data["mode"] == "live" and data["review"]["decision"] == decision and data["summary"]["run"] == 1
    assert data["limits"] == runner.validate_case(file.with_name("case.json"))["budget"]
    assert data["summary"]["unknown_usage_calls"] == 0
    assert data["summary"]["status"] == ("completed" if name == "cp_sat" else "blocked")
    assert data["publication"] == ("verified" if name == "cp_sat" else "blocked")
    assert data["review"]["report_sha256"] == data["digests"]["guidance.md"]
    assert data["review"]["checks"]["usage_checked"]
    assert data["summary"]["calls_total"] == len(data["calls"]) == requests
    assert data["summary"]["known_tokens"] == sum(c["total_tokens"] for c in data["calls"]) == tokens
    cost = sum(map(runner._peak_cost, data["calls"]))
    assert Decimal(data["summary"]["peak_estimate_cny"]) == cost
    assert cost <= Decimal(data["summary"]["conservative_cny"]) == Decimal(8)*tokens/1_000_000 <= 2
    for i, row in enumerate(data["calls"], 1):
        assert row["status"] == "returned" and row["total_tokens"] <= row["reserved_tokens"] and i == row["number"]
        assert all(re.fullmatch(r"[0-9a-f]{64}", row[k]) for k in ("request_sha256", "response_sha256"))
        assert "history" not in row and "content" not in row
    if name == "cp_sat":
        assert data["review"]["review"]["slacks"] == [0, 4, 26]
        assert data["independent_check"]["archive_sha256"] == data["review"]["workspace_sha256"]
        assert data["independent_check"]["files_checked"] == 22
        assert data["independent_check"]["passed"]
    else:
        assert data["review"]["review"]["registered_answers"] == 0
        assert "workspace_sha256" not in data["review"] and "independent_check" not in data
