"""公开材料的单次授权边界。仅限已冻结的输入，逐题独立复核。"""
from __future__ import annotations

import json
from pathlib import Path

from scripts.run_closeout import BACKEND, BudgetLedger, sha, validate_case


CASES = BACKEND / "app/guidance/examples/public_cases"
REFERENCES = BACKEND / "tests/fixtures/public_cases/reference"
LIVE = BACKEND / ".local/contest-20261214/live"
FROZEN = {
    "pails": "badd45576b3ae9930ddafff11d6404e7740eaf7289b024f6dcfd09d9f0bb4468",
    "norris": "50f664a4a109628ec93ee553856b238c50c2e2e891e7d234f80548e814330eac",
    "cutting": "84eeb1149d183fd5189ed0aaa09cb790678350abbfe1c1c14d6d637e839b88c9",
}
# The three one-shot authorizations are exhausted even in a fresh checkout
# where the private API traffic and the local ledger are not available.
CONSUMED = frozenset({"pails", "norris", "cutting"})

SAMPLES = BACKEND / "tests/fixtures/independent_samples"
SAMPLE_LIVE = BACKEND / ".local/contest-20261214/independent"
SAMPLE_SHA = {
    "cp_sat": "047c142a3627e3052cce0597242a63a25cb083ad7bbddfe73c25b3dd29935168",
    "cars": "12b52c438766778d294556bdb84e6cf132a86a0cd6e84b586382825814332cd0",
}
# Both additional grants were consumed on 2026-12-14. Public receipts outlive the local ledgers.
CONSUMED_SAMPLES = frozenset({"cp_sat", "cars"})
AUTHORIZED_SAMPLES: tuple[str, ...] = ()


def in_scope(case_path: Path, name: str, root: Path) -> bool:
    return any(name in cases or case_path.resolve().is_relative_to(folder) or root.resolve().is_relative_to(live)
               for folder, cases, live in [(CASES, FROZEN, LIVE), (SAMPLES, SAMPLE_SHA, SAMPLE_LIVE)])


def _check_previous(name):
    samples = name in SAMPLE_SHA
    base, frozen, live = (SAMPLES, SAMPLE_SHA, SAMPLE_LIVE) if samples else (CASES, FROZEN, LIVE)
    root = live / name
    run = root / "run-01"
    path = root / "ledger.json"
    if not path.is_file() or (root / "run.lock").exists():
        raise RuntimeError(f"{name}: missing or unfinished run, review required")
    spec = base / name / "case.json"
    if sha(spec) != frozen[name]:
        raise RuntimeError("prior case changed")
    limits = validate_case(spec)["budget"]
    ledger = BudgetLedger(path, limits, frozen[name])
    ledger.check_usage()
    runs = ledger.state["runs"]
    cost = ledger.spend_summary()
    if (len(runs) != 1 or runs[0]["status"] == "started" or ledger.remaining_seconds() < 0
            or not 1 <= cost["calls_total"] <= limits["max_calls"]
            or cost["charged_tokens"] > limits["max_total_tokens"]):
        raise RuntimeError(f"{name}: stop, prior run outside authorization")
    receipt = run / "run_summary.json"
    review = root / "review.json"
    if not review.is_file() or not receipt.is_file():
        raise RuntimeError(f"{name}: missing independent review")
    summary = json.loads(receipt.read_bytes())
    decision = json.loads(review.read_bytes())
    report = run / "guidance.md"
    if (decision.get("decision") not in {"correct", "no_publication", "incomplete_without_error"}
            or decision.get("ledger_sha256") != sha(path)
            or decision.get("summary_sha256") != sha(receipt)
            or "report_sha256" not in decision
            or decision["report_sha256"] != (sha(report) if report.is_file() else None)
            or any(summary.get(key) != value for key, value in cost.items())
            or summary.get("status") != runs[0]["status"] or summary.get("seconds") != runs[0]["seconds"]
            or summary.get("stop_reason")
            or any(summary.get(key) is not True for key in (
                "persistent_config_unchanged", "code_unchanged", "task_unchanged",
                "attachments_unchanged", "credential_scan_passed"))):
        raise RuntimeError(f"{name}: review did not clear this run")


def preflight(case_path: Path, suite_root: Path) -> None:
    case = validate_case(case_path)
    name = case["case_id"]
    samples = name in SAMPLE_SHA
    base, frozen, live = (SAMPLES, SAMPLE_SHA, SAMPLE_LIVE) if samples else (CASES, FROZEN, LIVE)
    if (name not in frozen or case_path.resolve() != base / name / "case.json"
            or suite_root.resolve() != live / name or sha(case_path) != frozen[name]):
        raise ValueError("public trials require the fixed input, budget and ledger directory")
    if samples and name not in AUTHORIZED_SAMPLES:
        raise RuntimeError(f"{name}: no current authorization")
    if name in CONSUMED | CONSUMED_SAMPLES or (suite_root / "ledger.json").exists() or (suite_root / "run-01").exists():
        raise RuntimeError(f"{name}: authorization already used")
    for previous in (AUTHORIZED_SAMPLES if samples else FROZEN):
        if previous == name:
            break
        _check_previous(previous)
