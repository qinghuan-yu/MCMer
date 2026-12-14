"""Synthetic external verdicts only. These tests are not model evaluations."""
import hashlib
import json
import sys

import pytest


def _batch(tmp_path, *, stage="trial", integers=None, sampling="observational"):
    n, b, default = (12, 4, 6) if stage == "trial" else (85, 10, 42)
    cases, rows = [], []
    for index in range(n + b):
        identifier = f"problem-{index}"
        digest = hashlib.sha256(identifier.encode()).hexdigest()
        kind = "integer" if index < (default if integers is None else integers) else "regression"
        cases.append(dict(id=identifier, family=kind, problem_sha256=digest,
                          expected="solve" if index < n else "block"))
        rows.append(dict(id=identifier, problem_sha256=digest, version="frozen-v1", reviewer="independent",
                         verdict="complete" if index < n else "correct_block"))
    manifest = {"stage": stage, "sampling": sampling, "version": "frozen-v1", "cases": cases}
    return manifest, rows


def _score(tmp_path, manifest, rows, *, recorded_hash=None, **kwargs):
    from scripts.score_delivery import score_delivery

    plan, reviews = tmp_path / "plan.json", tmp_path / "reviews.json"
    plan.write_text(json.dumps(manifest), encoding="utf-8")
    digest = recorded_hash or hashlib.sha256(plan.read_bytes()).hexdigest()
    reviews.write_text(json.dumps({"manifest_sha256": digest, "receipts": rows}), encoding="utf-8")
    return score_delivery(plan, reviews, **kwargs)


def test_trial_scores_all_original_problems_once(tmp_path):
    manifest, rows = _batch(tmp_path)
    rows[0]["verdict"], rows[6]["verdict"] = "refused", "partial"
    receipt = _score(tmp_path, manifest, rows[::-1])
    assert receipt["thresholds_met"]
    assert receipt["scope"] == "external_verdict_summary_only"
    assert receipt["lower_bounds"] is None
    totals = receipt["overall"]
    assert [totals[key] for key in ("N", "P", "W", "C", "B", "correct_blocks")] == [12, 11, 0, 10, 4, 4]
    assert totals["completion_rate"] == pytest.approx(10 / 12)
    assert totals["publication_rate"] == pytest.approx(11 / 12)
    assert totals["published_accuracy"] == 1
    assert totals["wrong_rate"] == 0
    assert receipt["by_family"]["integer"]["completion_rate"] == pytest.approx(5 / 6)
    assert receipt["by_family"]["integer"]["verdicts"]["refused"] == 1


@pytest.mark.parametrize("verdict", ["incorrect_block", "wrong"])
def test_bad_block_vetoes_an_otherwise_perfect_batch(tmp_path, verdict):
    manifest, rows = _batch(tmp_path)
    rows[-1]["verdict"] = verdict
    result = _score(tmp_path, manifest, rows)
    assert result["overall"]["W"] == 0 and result["overall"]["correct_blocks"] == 3
    assert not result["thresholds_met"]


def test_no_publication_and_wrong_publication(tmp_path):
    manifest, rows = _batch(tmp_path)
    rows[0]["verdict"] = "wrong"
    result = _score(tmp_path, manifest, rows)
    assert not result["thresholds_met"]
    assert result["overall"]["published_accuracy"] == pytest.approx(11 / 12)
    assert result["overall"]["wrong_rate"] == pytest.approx(1 / 12)
    for row in rows[:12]:
        row["verdict"] = "failed"
    result = _score(tmp_path, manifest, rows)
    assert result["overall"]["published_accuracy"] is None
    assert not result["thresholds_met"]


def test_formal_threshold_and_conditional_confidence_bounds(tmp_path):
    manifest, rows = _batch(tmp_path, stage="formal", sampling="independent_equal")
    for i in [*range(6), *range(42, 49)]:
        rows[i]["verdict"] = "refused"
    result = _score(tmp_path, manifest, rows)
    assert result["thresholds_met"]
    assert result["overall"]["C"] == result["overall"]["P"] == 72
    bounds = result["lower_bounds"]
    assert bounds["published_accuracy"] == pytest.approx(0.025**(1 / 72))
    assert bounds["completion_rate"] == pytest.approx(0.75268, abs=1e-5)
    manifest["sampling"] = "observational"
    assert _score(tmp_path, manifest, rows)["lower_bounds"] is None
    rows[6]["verdict"] = "partial"
    assert not _score(tmp_path, manifest, rows)["thresholds_met"]


@pytest.mark.parametrize("stage,n_integer,n_failed", [
    ("formal", 19, 0), ("formal", 20, 6), ("trial", 6, 2),
])
def test_overall_success_cannot_override_family_gate(tmp_path, stage, n_integer, n_failed):
    manifest, rows = _batch(tmp_path, stage=stage, integers=n_integer)
    for row in rows[:n_failed]:
        row["verdict"] = "failed"
    assert not _score(tmp_path, manifest, rows)["thresholds_met"]


@pytest.mark.parametrize("mutation", [
    "version", "missing", "duplicate", "replacement", "different_input", "duplicate_problem",
    "unresolved", "wrong_expectation", "extra_case", "altered_manifest", "external_digest",
])
def test_rejects_mixed_or_replaced_batches(tmp_path, mutation):
    manifest, rows = _batch(tmp_path)
    options = {}
    if mutation == "version":
        rows[0]["version"] = "retry-on-v2"
    elif mutation == "missing":
        rows.pop(0)
    elif mutation == "duplicate":
        rows[0] = rows[1]
    elif mutation == "replacement":
        rows[0]["id"] = "new"
    elif mutation == "different_input":
        rows[0]["problem_sha256"] = "0" * 64
    elif mutation == "duplicate_problem":
        rows[0]["problem_sha256"] = manifest["cases"][0]["problem_sha256"] = rows[1]["problem_sha256"]
    elif mutation == "unresolved":
        rows[0]["verdict"] = "undecided"
    elif mutation == "wrong_expectation":
        rows[0]["verdict"] = "correct_block"
    elif mutation == "extra_case":
        manifest["cases"].append(manifest["cases"][0])
    elif mutation == "altered_manifest":
        options["recorded_hash"] = "a" * 64
    elif mutation == "external_digest":
        options["expected_manifest_sha256"] = "b" * 64
    with pytest.raises(ValueError):
        _score(tmp_path, manifest, rows, **options)


def test_cli_exit_codes_and_frozen_digest(tmp_path, monkeypatch, capsys):
    from scripts.score_delivery import main

    manifest, rows = _batch(tmp_path)
    digest = _score(tmp_path, manifest, rows)["manifest_sha256"]
    reviews = tmp_path / "reviews.json"
    monkeypatch.setattr(sys, "argv", ["score_delivery", str(tmp_path / "plan.json"), str(reviews),
                                      "--manifest-sha256", digest])
    assert main() == 0
    assert json.loads(capsys.readouterr().out)["external_digest_checked"]
    rows[0]["verdict"] = "wrong"
    _score(tmp_path, manifest, rows)
    assert main() == 1
    assert not json.loads(capsys.readouterr().out)["thresholds_met"]
    reviews.write_text('{"receipts": [], "receipts": []}', encoding="utf-8")
    assert main() == 2
    assert "duplicate JSON key" in json.loads(capsys.readouterr().out)["error"]
