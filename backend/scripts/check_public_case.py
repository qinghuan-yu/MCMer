"""只读判定公开案例。参考值只在调用结束后的独立校验进程中加载。"""
from __future__ import annotations

import argparse
from contextlib import redirect_stdout
import csv
from hashlib import sha256
import json
from fractions import Fraction
from itertools import product
from math import floor, sqrt
from pathlib import Path
import sys

from scripts.public_trials import CASES, FROZEN, REFERENCES, SAMPLES, SAMPLE_SHA
from scripts.run_closeout import sha, validate_case
from scripts.verify_anscombe_fit import check_fitted_observations, check_published_coefficients, reference_fit
from scripts.verify_ortools_simple_mip import check_answer_table, number


def pails(solution):
    """核对第 4 组两个列的域、允许次数、全部可行点和对应答案。"""
    x, y, capacity, official = json.loads((REFERENCES / "pails.json").read_bytes())[3]
    if [x, y, capacity] != list(map(int, (CASES / "pails/question.txt").read_text(encoding="utf-8").splitlines()[-1].split())):
        raise ValueError("different input")
    model = solution["compiled_model"]
    objective = [number(n) for n in model["objective"]]
    labels = model["variable_labels"]
    if (len(labels) != 2 or len(set(labels)) != 2 or set(labels) != set(solution["decision_values"])
            or model["objective_sense"] != "maximize" or sorted(objective) != [x, y]
            or [number(n) for n in model["integrality"]] != [1, 1]):
        raise ValueError("expected two nonnegative integer pour counts maximizing total volume")
    i, j = objective.index(x), objective.index(y)
    rows = []
    for row, low, high in zip([[1, 0], [0, 1], *model["matrix"]],
                              [*model["lower_bounds"], *model["constraint_lower"]],
                              [*model["upper_bounds"], *model["constraint_upper"]], strict=True):
        if len(row) != 2:
            raise ValueError("incorrect row width")
        a, b = number(row[i]), number(row[j])
        if low is not None:
            rows.append((-a, -b, -number(low)))
        if high is not None:
            rows.append((a, b, number(high)))
    if not (any(a < 0 and b == 0 and floor(rhs/-a) == 0 for a, b, rhs in rows)
            and any(b < 0 and a == 0 and floor(rhs/-b) == 0 for a, b, rhs in rows)
            and any(a > 0 and a*y == b*x and floor(rhs*x/a) == capacity for a, b, rhs in rows)):
        raise ValueError("missing original capacity or nonnegative domains")
    points = [(s, m) for s, m in product(range(capacity//x + 1), range(capacity//y + 1)) if s*x + m*y <= capacity]
    if any(a*s + b*m > rhs for s, m in points for a, b, rhs in rows):
        raise ValueError("extra restrictions exclude a valid pair")
    optimum = max(s*x + m*y for s, m in points)
    small, medium = (number(solution["decision_values"][labels[k]]) for k in (i, j))
    if ((small, medium) not in points or small*x + medium*y != optimum
            or number(solution["objective_value"]) != optimum or optimum != official):
        raise ValueError("wrong maximum or decision")
    return {"small": int(small), "medium": int(medium), "optimum": optimum, "feasible": len(points),
            "unused_capacity": capacity - optimum}


def cp_sat(solution):
    """Three integer columns. Check the submitted inequalities against the source, then every feasible point."""
    model = solution["compiled_model"]
    labels = model["variable_labels"]
    if (len(labels) != 3 or set(labels) != set("xyz") or set(solution["decision_values"]) != set(labels)
            or [number(i) for i in model["integrality"]] != [1, 1, 1]):
        raise ValueError("three integer decision columns required")

    def xyz(values):
        columns = dict(zip(labels, values, strict=True))
        return tuple(number(columns[k]) for k in "xyz")

    if model["objective_sense"] != "maximize" or xyz(model["objective"]) != (2, 2, 3):
        raise ValueError("wrong three-variable objective")
    rows = []
    axes = [[int(a == b) for b in labels] for a in labels]
    for row, lo, hi in zip([*axes, *model["matrix"]], [*model["lower_bounds"], *model["constraint_lower"]],
                           [*model["upper_bounds"], *model["constraint_upper"]], strict=True):
        vector = xyz(row)
        if lo is not None:
            rows.append((tuple(-v for v in vector), -number(lo)))
        if hi is not None:
            rows.append((vector, number(hi)))
    # Each source row has coprime integer coefficients. Positive rescaling and
    # integer rounding of a fractional right hand side preserve its lattice points.
    originals = [((-1, 0, 0), 0), ((0, -1, 0), 0), ((0, 0, -1), 0),
                 ((2, 7, 3), 50), ((3, -5, 7), 45), ((5, 2, -6), 37)]
    for coefficients, bound in originals:
        i = next(i for i, v in enumerate(coefficients) if v)
        for vector, rhs in rows:
            factor = vector[i] / coefficients[i]
            if factor > 0 and tuple(c * factor for c in coefficients) == vector and floor(rhs / factor) == bound:
                break
        else:
            raise ValueError("missing source domain or inequality")

    # The nonnegative domains and first inequality give a finite, solver-independent box.
    points = [(x, y, z) for x, y, z in product(range(26), range(8), range(17))
              if 2*x + 7*y + 3*z <= 50 and 3*x - 5*y + 7*z <= 45 and 5*x + 2*y - 6*z <= 37]
    if any(a*x + b*y + c*z > rhs for (a, b, c), rhs in rows for x, y, z in points):
        raise ValueError("additional constraint excludes an original feasible point")
    best = max(2*x + 2*y + 3*z for x, y, z in points)
    winners = [[x, y, z] for x, y, z in points if 2*x + 2*y + 3*z == best]
    if (best != 35 or winners != [[7, 3, 5]] or number(solution["objective_value"]) != best
            or [number(solution["decision_values"][k]) for k in "xyz"] not in winners):
        raise ValueError("published answer or enumeration disagrees with the official example")
    x, y, z = winners[0]
    return {"candidates": 26 * 8 * 17, "feasible": len(points), "optimum": best, "optimal_points": winners,
            "slacks": [(50-2*x-7*y-3*z)/2, 45-3*x+5*y-7*z, 37-5*x-2*y+6*z]}


def norris(results, support, report, *, nodes=()):
    with (CASES / "norris/Norris.csv").open(encoding="utf-8", newline="") as stream:
        rows = csv.reader(stream, strict=True)
        if next(rows) != ["y", "x"]:
            raise ValueError("different column order")
        pairs = [(Fraction(x), Fraction(y)) for y, x in rows]
    if len(pairs) != 36:
        raise ValueError("incomplete dataset")
    ref = reference_fit(pairs)
    certified = {"intercept": Fraction("-0.262323073774029"), "slope": Fraction("1.00211681802045")}
    if any(abs(ref[k] - v) > Fraction(1, 10**14) for k, v in certified.items()):
        raise ValueError("reference differs from NIST certification")
    return _line_audit(results, support, report, pairs, ref, certified, nodes)


def cars(results, support, report, *, nodes=()):
    with (SAMPLES / "cars/cars.csv").open(encoding="utf-8", newline="") as stream:
        rows = csv.reader(stream, strict=True)
        if next(rows) != ["speed", "dist"]:
            raise ValueError("different speed or distance column")
        pairs = [(Fraction(speed), Fraction(dist)) for speed, dist in rows]
    if len(pairs) != 50:
        raise ValueError("incomplete cars dataset")
    # Pair differences eliminate the intercept without forming the design matrix.
    diffs = [(x-u, y-v) for i, (x, y) in enumerate(pairs) for u, v in pairs[:i]]
    slope = sum(dx*dy for dx, dy in diffs) / sum(dx*dx for dx, _ in diffs)
    intercept = sum(y-slope*x for x, y in pairs) / len(pairs)
    ref = {"intercept": intercept, "slope": slope}
    if ref != reference_fit(pairs):
        raise ValueError("inconsistent independent fits")
    check = _line_audit(results, support, report, pairs, ref, ref, nodes)
    check["sse"] = str(sum((y-intercept-slope*x)**2 for x, y in pairs))
    return check


def _line_audit(results, support, report, pairs, ref, certified, nodes):
    check_fitted_observations(results, pairs, ref, supporting_outputs=support, nodes=nodes)
    published = check_published_coefficients(report, results, ref)
    if any(abs(number(published[k]) - v) > Fraction(1, 10**8) for k, v in certified.items()):
        raise ValueError("insufficient coefficient accuracy")
    evidence = [*results, *(row for rows in support.values() for row in rows.values())]
    fits = [r["value"] for r in evidence if isinstance(r["value"], dict) and "observed" in r["value"]]
    errors = [y - ref["intercept"] - ref["slope"] * x for x, y in pairs]
    if not fits:
        raise ValueError("no complete fit")
    for fit in fits:
        for k, v in ref.items():
            if abs(number(fit["named_coefficients"][k]) - v) > Fraction(1, 10**8):
                raise ValueError("incorrect coefficients")
        for err, (x, y), predicted, residual in zip(errors, pairs, fit["predicted"], fit["residuals"], strict=True):
            if max(abs(y-err-number(predicted)), abs(err-number(residual))) > Fraction(1, 10**8):
                raise ValueError("incorrect fitted value or residual")
    mean = sum(y for x, y in pairs) / len(pairs)
    sse = sum(e*e for e in errors)
    return {"pairs": len(pairs), "exact": {k: str(v) for k, v in ref.items()}, "published": published,
            "residual_standard_deviation": sqrt(sse/(len(pairs)-2)),
            "r_squared": float(1 - sse/sum((y-mean)**2 for x, y in pairs))}


def cutting(solution, report):
    ref = json.loads((REFERENCES / "cutting.json").read_bytes())
    if solution["order_count"] != ref["permutations"] or len(solution["scenarios"]) != 4:
        raise ValueError("missing labeled orders or price scenarios")
    fixed = solution["scenarios"][:3]
    for case, expected in zip(fixed, ref["points"], strict=True):
        orders = sorted(o for group in case["optimal"] for o in group["orders"])
        if (case["r"] != expected["r"] or case["range"] != [expected["e"]] * 2
                or orders != sorted(expected["orders"]) or case["minimum_at_start"] != expected["cost"]):
            raise ValueError("incorrect fixed-price result")
    if fixed[2]["greedy"]["best"] != ref["points"][2]["best_greedy"]:
        raise ValueError("failed greedy counterexample")
    interval = solution["scenarios"][-1]
    target = ref["interval"]
    before, after = interval["optimal"]
    tie, = interval["ties"]
    if (interval["range"] != target["range"] or interval["r"] != target["r"]
            or {str(row["switches"]): row["base"] for row in interval["by_switches"]}
            != target["best_intercept_by_switches"]
            or before != {"range": ["2", "5/2"], "switches": 3, "base": "875/2", "orders": target["before"]}
            or after != {"range": ["5/2", "15"], "switches": 1, "base": "885/2", "orders": target["after"]}
            or tie != {"e": target["breakpoint"], "orders": sorted(target["at"]), "cost": "445"}):
        raise ValueError("incorrect cost envelope or missing optimal order")
    table = report.partition("## 最终答案与应填表格")[2].partition("## 分问题建模步骤")[0]
    for row in ("共 720 种", "374 元，DFLUBR、DFULBR", "437.5 元，FDLBUR、FLDBUR", "540.5 元，FLBDRU",
                "最少 542.5 元", "2 ≤ e ≤ 2.5 | 最低费用 437.5 + 3e 元，FDLBUR、FLDBUR",
                "2.5 ≤ e ≤ 15 | 最低费用 442.5 + e 元，FDBLUR",
                "e = 2.5 交点 | 并列最优 445 元，FDBLUR、FDLBUR、FLDBUR"):
        if row not in table:
            raise ValueError(f"missing or incorrect cutting table item: {row}")
    if any(key not in report for key in ("动态规划", "面积费", "换向", "贪心", "零换向费", "交换", "dᵢ/cᵢ")):
        raise ValueError("missing method, greedy analysis or exchange rule")
    return {"order_count": 720, "fixed_minima": [s["minimum_at_start"] for s in fixed],
            "best_greedy_third": fixed[2]["greedy"]["best"], "breakpoint": tie["e"],
            "orders_at_breakpoint": tie["orders"], "cost_at_breakpoint": tie["cost"]}


def check_publication(name, registry, report, *, nodes=()):
    results = registry["verified_results"]
    if not results or registry.get("blocked_results"):
        raise ValueError("incomplete answer set")
    if name in {"norris", "cars"}:
        checker = norris if name == "norris" else cars
        return checker(results, registry.get("supporting_outputs", {}), report, nodes=nodes)
    if name == "cutting":
        checks = [cutting(row["value"], report) for row in results if not row.get("support_ref")]
        if not checks or any(item != checks[0] for item in checks):
            raise ValueError("incomplete or inconsistent cutting results")
        return checks[0]
    if name in {"pails", "cp_sat"}:
        checks = []
        for row in results:
            solution = row["value"]
            check = pails(solution) if name == "pails" else cp_sat(solution)
            check_answer_table(report, row, ["objective_value", *solution["decision_values"]], results)
            checks.append(check)
        if any(check != checks[0] for check in checks):
            raise ValueError("contradictory results")
        return checks[0]
    raise ValueError("unsupported case")


_REFERENCE_SHA256 = {
    "pails": "8110b1d27ead00e8bca417d8a7fc1e0a7a2ec69af7610b0ccf7de2f98459e5d3",
    "cutting": "ef20a0d0b69694e441971620ef468dae48752f922ebd330d44b07a9ec9431cc1",
}


def verify_public_archive(name: str, archive: Path, *, expected_sha256: str) -> dict:
    """Validate one bounded extraction against both its runtime evidence and the public originals."""
    from app.guidance.provenance import read_example
    from app.guidance.public_examples import PublicCase
    from scripts.verify_workspace import original_input_paths, verify_workspace

    def check_case(root, manifest, registry):
        originals = original_input_paths(root, manifest)
        nodes = json.loads((root / "execution_plan.json").read_bytes())["graph"]["nodes"]
        report = (root / "guidance.md").read_text(encoding="utf-8")
        if name in SAMPLE_SHA:
            spec = SAMPLES / name / "case.json"
            if sha(spec) != SAMPLE_SHA[name]:
                raise ValueError("changed public sample")
            sample = validate_case(spec)
            expected = {"inputs/question/question.txt": sample["task_sha256"],
                        **{"data/" + r["file"]: r["sha256"] for r in sample["attachments"]}}
            if (originals != set(expected)
                    or any(sha(root / path) != digest for path, digest in expected.items())):
                raise ValueError("different sample or inputs")
            return {"case_id": name, "case_sha256": sha(spec),
                    "independent": check_publication(name, registry, report, nodes=nodes)}
        case = PublicCase.load(name)
        if (case.receipt["case_sha256"] != FROZEN[name]
                or originals != set(case.originals)
                or any((root / path).read_bytes() != contents for path, contents in case.originals.items())):
            raise ValueError("different public case or input inventory")
        note = read_example(root)
        if note and note != case.note:
            raise ValueError("different public example")
        if name in _REFERENCE_SHA256:
            reference = (REFERENCES / f"{name}.json").read_bytes()
            if sha256(reference).hexdigest() != _REFERENCE_SHA256[name]:
                raise ValueError("independent reference checksum mismatch")
        return {
            "case_id": name, "case_sha256": FROZEN[name], "example_mode": note.get("example_mode", "unmarked"),
            "independent": check_publication(name, registry, report, nodes=nodes),
        }

    receipt = verify_workspace(archive, expected_sha256=expected_sha256, check_case=check_case)
    receipt.update(receipt.pop("public_case", {}))
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=sorted(FROZEN | SAMPLE_SHA))
    parser.add_argument("archive", type=Path)
    parser.add_argument("--sha256", required=True, help="下载时另存的 ZIP 摘要")
    args = parser.parse_args()
    with redirect_stdout(sys.stderr):
        receipt = verify_public_archive(args.case, args.archive, expected_sha256=args.sha256)
    print(json.dumps(receipt, ensure_ascii=True, allow_nan=False, indent=2))
    return 0 if receipt["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
