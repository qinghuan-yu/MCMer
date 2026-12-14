"""真题回归。仅替代对话，实际执行七阶段工作流、报告和工作区核验。"""
import asyncio
import csv
from fractions import Fraction
import json
from math import isclose, sqrt
from pathlib import Path

import pytest

from app.artifacts.workspace_archive import build_workspace_archive
from app.guidance import workflow
from app.guidance.offline_examples import _proposal, _review
from math_tool_fixtures import scripted_model_reply
from scripts.public_trials import CASES, REFERENCES
from scripts.run_closeout import prepare_run, sha, validate_request
from scripts.verify_anscombe_fit import check_fitted_observations, check_published_coefficients, reference_fit
from scripts.verify_workspace import verify_workspace


OFFICIAL = json.loads((REFERENCES / "pails.json").read_bytes())


def _buckets(edit):
    def terms():
        return [{"variable": {"variable_id": name}, "coefficient": {"kind": "parameter", "parameter_id": key}}
                for name, key in (("a", "small"), ("b", "medium"))]

    edit["variables"] = [{"id": name, "domain": "integer", "lower_bound": 0} for name in ("a", "b")]
    edit["objective"]["terms"] = terms()
    edit["constraints"] = [{"id": "capacity", "terms": terms(), "relation": "less_equal",
                            "rhs": {"kind": "parameter", "parameter_id": "capacity"}}]
    return edit


def _line(edit):
    sub, = edit["architecture"]["subproblems"]
    sub["data"] = [{"id": "observations", "source_ref": "data/Norris.csv", "fields": {"x": "x", "y": "y"}}]
    read, fit = sub["operators"]
    read.update(inputs={"source": "data/Norris.csv"}, parameters={"sheet": 0})
    fit["inputs"] = {"x": "table.x", "y": "table.y"}
    return edit


def _replies(name, outgoing):
    line = name == "norris"

    class Offline:
        def __init__(self, **settings):
            self.__dict__.update(settings)

        async def chat(self, *, agent_name, history, **kwargs):
            validate_request(dict(agent_name=agent_name, history=history, **kwargs),
                             allowed_data={"Norris.csv"} if line else set())
            outgoing.append(json.dumps(history, ensure_ascii=False))
            context = json.loads(history[1]["content"])
            if agent_name == "GuidanceDecomposerStructure":
                reply = {"subproblems": [{"id": "example", "depends_on_subproblem_ids": [],
                                          "objective": "拟合带截距直线" if line else "求整桶可装入的最大奶量"}]}
            elif agent_name == "GuidanceDecomposerFacts":
                blocks = context["input_catalog"]["blocks"]
                target = "Norris.csv" if line else "26 783 882"
                row = next(b for b in blocks if target in b["text"])
                values = {"sample": 36} if line else {"small": 26, "medium": 783, "capacity": 882}
                reply = {"locked_facts": [{"fact_id": k, "semantic_key": k, "value": v, "unit": "",
                          "statement": row["text"], "source_refs": [row["source_ref"]], "subproblem_ids": ["example"]}
                          for k, v in values.items()], "uncertainties": []}
            elif agent_name == "GuidanceModeler":
                if any(m["role"] == "tool" for m in history):
                    raise ValueError(history[-2:])
                draft = _proposal(line, context["locked_facts"])
                reply = _line(draft) if line else _buckets(draft)
            elif agent_name == "GuidanceModelReviewer_example":
                reply = _review(line)
                if not line:
                    checks = reply["mathematical_checks"]
                    checks[:2] = [{**checks[0], "requirement_id": k, "model_paths": [
                        f"/execution_components/0/model/parameters/{i}"]}
                        for i, k in enumerate(("small", "medium", "capacity"))]
            else:
                raise ValueError(agent_name)
            return scripted_model_reply(reply, kwargs)
    return Offline


def deliver(name, root, monkeypatch, replies=None):
    task = prepare_run(CASES / name / "case.json", root)
    outgoing = []
    monkeypatch.setattr(workflow, "LLM", replies or _replies(name, outgoing))

    async def events():
        return [e async for e in workflow.build_default_guidance_pipeline().run(root.name, task)]

    stream = asyncio.run(events())
    if outgoing:
        for forbidden in (str(root).replace("\\", "\\\\"), "reference/pails", "0.262323073", "1.0021168180",
                          "Norris.dat", "portfolio_task", "SAMPLE OUTPUT", "runtime_config.json"):
            assert all(forbidden not in request for request in outgoing), forbidden
    assert stream[-1]["data"]["status"] == "completed", (root / "guidance.md").read_text(encoding="utf-8")
    package = build_workspace_archive(root.name, root, task_status="completed")
    try:
        receipt = verify_workspace(package, expected_sha256=sha(package))
    finally:
        package.unlink()
    assert receipt["passed"], receipt.get("reason")
    return receipt["calculations"], (root / "guidance.md").read_text(encoding="utf-8"), json.loads(
        (root / "result_registry.json").read_bytes())


@pytest.mark.parametrize("x,y,m,expected", OFFICIAL)
def test_ten_official_pails_outputs_against_reachable_volumes_and_production_solver(tmp_path, x, y, m, expected):
    from app.guidance.operator_runtimes.milp import solve_milp
    from app.guidance.model_validation.integer_proof import enumerate_optimum

    reachable = {0}
    for amount in range(m + 1):
        if amount in reachable:
            reachable.update(amount + step for step in (x, y) if amount + step <= m)
    assert max(reachable) == expected
    model = dict(objective=[x, y], variable_labels=["a", "b"], objective_sense="maximize",
                 integrality=[1, 1], lower_bounds=[0, 0], upper_bounds=[None, None],
                 constraint_labels=["capacity"], matrix=[[x, y]], constraint_lower=[None],
                 constraint_upper=[m], provenance=[])
    solution = solve_milp(inputs={}, parameters={"compiled_model": model}, random_seed=None, work_dir=tmp_path)["solution"]
    proof = enumerate_optimum(model, candidate=solution["x"])
    assert proof.objective == expected
    assert isclose(solution["objective_value"], expected, abs_tol=1e-8)


def test_pails_four_default_pipeline_and_recalculated_archive(tmp_path, monkeypatch):
    from scripts.check_public_case import check_publication

    (proof,), report, registry = deliver("pails", tmp_path / "trial", monkeypatch)
    x, y, m, answer = OFFICIAL[3]
    feasible = [(a, b) for a in range(m // x + 1) for b in range(m // y + 1) if x*a + y*b <= m]
    assert [(a, b) for a, b in feasible if a*x+b*y == answer] == [(3, 1)]
    assert proof["decisions"] == {"a": 3, "b": 1}
    assert proof["objective"] == str(answer) and proof["feasible_count"] == len(feasible)
    assert "| objective_value | 861" in report
    assert check_publication("pails", registry, report)["optimum"] == 861
    with pytest.raises(ValueError):
        check_publication("pails", registry, report.replace("| objective_value | 861", "| objective_value | 862"))


def test_norris_original_y_then_x_all_rows_and_certified_values(tmp_path, monkeypatch):
    from scripts.check_public_case import check_publication
    with (CASES / "norris/Norris.csv").open(encoding="utf-8", newline="") as stream:
        rows = csv.reader(stream)
        assert next(rows) == ["y", "x"]
        pairs = [(Fraction(x), Fraction(y)) for y, x in rows]
    assert len(pairs) == 36
    expected = reference_fit(pairs)
    assert abs(float(expected["intercept"]) + 0.262323073774029) < 1e-14
    assert abs(float(expected["slope"]) - 1.00211681802045) < 1e-14
    resid = [y - expected["intercept"] - expected["slope"] * x for x, y in pairs]
    sse = sum(v*v for v in resid)
    mean = sum(y for x, y in pairs) / len(pairs)
    assert abs(sqrt(sse/34) - 0.884796396144373) < 1e-14
    assert abs(1 - sse/sum((y-mean)**2 for x, y in pairs) - 0.999993745883712) < 1e-14
    (proof,), report, results = deliver("norris", tmp_path / "trial", monkeypatch)
    assert proof["coefficients"] == {k: str(v) for k, v in expected.items()}
    assert proof["observations"] == len(pairs)
    answers = results["verified_results"]
    check_fitted_observations(answers, pairs, expected, supporting_outputs=results.get("supporting_outputs"))
    published = check_published_coefficients(report, answers, expected)
    assert all(abs(published[k] - float(v)) <= 1e-8 for k, v in expected.items())
    assert answers[0]["value"]["residuals"] == pytest.approx(list(map(float, resid)), rel=0, abs=1e-8)
    assert check_publication("norris", results, report)["pairs"] == 36
    with pytest.raises(ValueError):
        check_publication("norris", results, report.replace("| slope | 1.002116", "| slope | 1.002117"))
    answers[0]["value"]["residuals"][35] += 0.000001
    with pytest.raises(ValueError, match="residual"):
        check_publication("norris", results, report)
