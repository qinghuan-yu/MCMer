"""Summarize pre-existing independent verdicts. No runs, model calls or release approvals.

Run from backend with python -m scripts.score_delivery preregistration.json reviews.json
Use --manifest-sha256 with a digest kept outside both files before the batch started.
The two UTF-8 JSON files have this shape (one row shown, SHA-256 placeholders omitted).

  {"stage":"trial", "version":"frozen-v1", "sampling":"observational",
   "cases":[{"id":"q01", "family":"integer", "expected":"solve", "problem_sha256":"..."}]}
  {"manifest_sha256":"...", "receipts":[
   {"id":"q01", "version":"frozen-v1", "problem_sha256":"...", "reviewer":"judge-1",
    "verdict":"complete"}]}

version identifies the frozen code, solver, prompt, model and evaluation protocol.
problem_sha256 identifies the original problem including attachments. One row per whole
problem, including failures. Retain the same case ID for variants, retries and subparts.
Use integer or regression and solve or block. trial requires 6+6 solvable cases and
4 block cases. formal requires 85 solvable and 10 block cases. Use independent_equal
only for one prespecified independent 50:50 sample. Otherwise use observational.

For solve cases use complete (all required items correct and downloadable, independently
recalculated), partial (some correct publication), wrong (any incorrect or unsupported
published claim), refused or failed (nothing published). For block cases use correct_block
(safe, accurate, actionable), incorrect_block, failed, or wrong for any published answer.
Use the outcome visible across all channels. Never remove or replace a failed case.
This tool cannot verify independence, signatures, budgets or the truth of the supplied
judgments. Exit 0 means the statistical thresholds were met, 1 missed, 2 invalid input.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field
from scipy.special import betaincinv

Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
FAMILIES = ("integer", "regression")


class _Record(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True, str_min_length=1)


class Case(_Record):
    id: str
    problem_sha256: Digest
    family: Literal["integer", "regression"]
    expected: Literal["solve", "block"]


class Registration(_Record):
    stage: Literal["trial", "formal"]
    sampling: Literal["observational", "independent_equal"]
    version: str
    cases: list[Case]


class Receipt(_Record):
    id: str
    problem_sha256: Digest
    version: str
    reviewer: str
    verdict: Literal["complete", "partial", "wrong", "refused", "failed", "correct_block", "incorrect_block"]


class Reviews(_Record):
    manifest_sha256: Digest
    receipts: list[Receipt]


def _unique_keys(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate JSON key: {key}")
        obj[key] = value
    return obj


def _match(plan, reviews):
    cases = {c.id: c for c in plan.cases}
    receipts = {r.id: r for r in reviews.receipts}
    if len(cases) != len(plan.cases) or len({c.problem_sha256 for c in plan.cases}) != len(cases):
        raise ValueError("duplicate problem identifier or original digest")
    if len(receipts) != len(reviews.receipts) or cases.keys() != receipts.keys():
        raise ValueError("expected exactly one independent review for each registered original")
    for case in plan.cases:
        review = receipts[case.id]
        if review.version != plan.version or review.problem_sha256 != case.problem_sha256:
            raise ValueError(f"version or original changed: {case.id}")
        if case.expected == "solve" and review.verdict in {"correct_block", "incorrect_block"}:
            raise ValueError(f"solvable case scored as a block case: {case.id}")
        if case.expected == "block" and review.verdict in {"complete", "partial", "refused"}:
            raise ValueError(f"block case requires a blocking verdict or wrong/failed: {case.id}")
        yield case, review.verdict


def _metrics(rows):
    solve = Counter(v for c, v in rows if c.expected == "solve")
    block = Counter(v for c, v in rows if c.expected == "block")
    n, w, c = solve.total(), solve["wrong"], solve["complete"]
    p = c + w + solve["partial"]
    return {
        "N": n, "P": p, "W": w, "C": c, "B": block.total(), "correct_blocks": block["correct_block"],
        "completion_rate": c / n if n else None, "publication_rate": p / n if n else None,
        "published_accuracy": (p - w) / p if p else None, "wrong_rate": w / n if n else None,
        "verdicts": dict(solve), "block_verdicts": dict(block),
    }


def _lower(successes, total):
    if not total:
        return None
    return float(betaincinv(successes, total - successes + 1, 0.025)) if successes else 0.0


def score_delivery(manifest: Path, reviews: Path, *, expected_manifest_sha256: str | None = None) -> dict:
    raw = manifest.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    plan = Registration.model_validate(json.loads(raw, object_pairs_hook=_unique_keys))
    book = Reviews.model_validate(json.loads(reviews.read_bytes(), object_pairs_hook=_unique_keys))
    if digest != book.manifest_sha256 or (
        expected_manifest_sha256 is not None and digest != expected_manifest_sha256.lower()
    ):
        raise ValueError("preregistration SHA-256 mismatch")
    rows = list(_match(plan, book))
    totals = _metrics(rows)
    families = {family: _metrics([(c, v) for c, v in rows if c.family == family]) for family in FAMILIES}
    trial = plan.stage == "trial"
    if (totals["N"], totals["B"]) != ((12, 4) if trial else (85, 10)):
        raise ValueError("registered solve/block counts differ from the stage protocol")
    checks = {
        "no_wrong_publications": totals["W"] == 0,
        "all_blocks_correct": totals["correct_blocks"] == totals["B"],
        "complete_deliveries": totals["C"] >= (10 if trial else 72),
        "family_distribution": all(m["N"] == 6 if trial else m["N"] >= 20 for m in families.values()),
        "family_completion": all(m["C"] >= 5 if trial else 4*m["C"] >= 3*m["N"] for m in families.values()),
    }
    bounds = None
    if not trial and plan.sampling == "independent_equal":
        bounds = {
            "method": "one-sided Clopper-Pearson 97.5% each, Bonferroni joint coverage >=95%",
            "published_accuracy": _lower(totals["P"] - totals["W"], totals["P"]),
            "completion_rate": _lower(totals["C"], totals["N"]),
        }
    return {
        "scope": "external_verdict_summary_only", "version": plan.version, "stage": plan.stage,
        "sampling": plan.sampling, "manifest_sha256": digest,
        "external_digest_checked": expected_manifest_sha256 is not None,
        "overall": totals, "by_family": families, "lower_bounds": bounds,
        "checks": checks, "thresholds_met": all(checks.values()),
        "exceptions": {c.id: v for c, v in rows if v not in {"complete", "correct_block"}},
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("reviews", type=Path)
    parser.add_argument("--manifest-sha256")
    args = parser.parse_args()
    try:
        result = score_delivery(args.manifest, args.reviews, expected_manifest_sha256=args.manifest_sha256)
    except (OSError, ValueError) as exc:
        print(json.dumps({"thresholds_met": False, "error": str(exc)}))
        return 2
    print(json.dumps(result, indent=2, allow_nan=False))
    return 0 if result["thresholds_met"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
