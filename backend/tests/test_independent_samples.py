"""Two documented examples. Only the offline client supplies model and review messages."""
import hashlib
import json
from pathlib import Path

import pytest

from app.guidance import workflow
from math_tool_fixtures import scripted_model_reply
from scripts.run_closeout import prepare_run, validate_case
from test_guidance_text_entry import client, run_task
import test_anscombe_linear_fit as line
import test_scipy_milp_guidance as integer


CASES = Path(__file__).parent / "fixtures/independent_samples"


@pytest.mark.parametrize("name", ["cp_sat", "cars"])
def test_only_the_frozen_public_inputs_can_reach_a_fresh_task(tmp_path, name):
    case = CASES / name / "case.json"
    source = validate_case(case)
    assert source["case_id"] == name
    assert source["budget"] == {
        "model": "deepseek-flash", "endpoint": "https://api.deepseek.com", "max_calls": 12,
        "max_total_tokens": 250000, "max_total_run_seconds": 720, "max_runs": 1, "max_cny": 2,
    }
    root = tmp_path / "run"
    task = prepare_run(case, root)
    assert task["source_question_text"] == (case.parent / "question.txt").read_text(encoding="utf-8").strip()
    assert {p.name for p in (root / "data").glob("*")} == ({"cars.csv"} if name == "cars" else set())
    assert {p.name for p in (root / "inputs").rglob("*") if p.is_file()} == {"question.txt"}
    assert not any(term in task["source_question_text"] for term in ("35", "(7, 3, 5)", "3.932", "-17.579"))
    if name == "cars":
        # Rebuild the source bytes, including the row numbers omitted from the modelling data.
        header, *rows = (root / "data/cars.csv").read_text(encoding="utf-8").splitlines()
        assert header == "speed,dist" and len(rows) == 50 and rows[16] == rows[17] == "13,34"
        raw = ("rownames," + header + "\n" + "".join(f"{i},{r}\n" for i, r in enumerate(rows, 1))).encode()
        assert hashlib.sha256(raw).hexdigest() == source["data_sha256"]
        assert hashlib.sha1(f"blob {len(raw)}\0".encode() + raw).hexdigest() == source["data_blob_sha1"]


def _integer_reply(reply, kwargs, *, wrong):
    if "indexed_data" in reply:
        reply["indexed_data"]["index_sets"][0]["values"] = ["x", "y", "z"]
        part, = reply["subproblems"]
        part["objective"] = "最大化 2x + 2y + 3z"
        for candidate in part["candidate_models"]:
            candidate["applicability_boundary"] = "三个非负整数变量。"
    elif "constraints" in reply:
        def terms(coefficients):
            return [{"variable": {"variable_id": key}, "coefficient": {"kind": "constant", "value": value}}
                    for key, value in zip("xyz", coefficients, strict=True)]
        reply["variables"].append({"id": "z", "domain": "integer", "lower_bound": 0})
        reply["objective"]["terms"] = terms([2, 2, 3])
        for row, values in zip(reply["constraints"], [[1, 3.5, 1.5], [3, -5, 7], [5, 2, -6]], strict=True):
            row["terms"] = terms(values)
        if wrong:
            # Exclude feasible points without changing the answer at the optimum.
            reply["constraints"][-1]["rhs"]["multiplier"] = 36 / 37
    elif "mathematical_checks" in reply:
        for check in reply["mathematical_checks"]:
            check["rationale"] = "核对三个整数变量及约束。"
    return scripted_model_reply(reply, kwargs)


class SampleInteger(integer.ScriptedIntegerExample):
    async def chat(self, *, agent_name, history, **kwargs):
        if agent_name != "GuidanceDecomposerFacts":
            return await super().chat(agent_name=agent_name, history=history, **kwargs)
        blocks = json.loads(history[1]["content"])["input_catalog"]["blocks"]
        rows = []
        for fact, rhs in zip(integer.ROW_IDS, (25, 45, 37), strict=True):
            block = next(b for b in blocks if f"≤ {rhs}" in b["text"])
            rows.append({"fact_id": fact, "semantic_key": fact, "value": rhs, "unit": "",
                         "statement": block["text"], "source_refs": [block["source_ref"]],
                         "subproblem_ids": ["integer_optimum"]})
        return scripted_model_reply({"locked_facts": rows, "uncertainties": []}, kwargs)


def _cars_reply(reply, kwargs, *, wrong):
    if "locked_facts" in reply:
        fact, = reply["locked_facts"]
        fact["value"] = 50
    if "model_id" in reply:
        part, = reply["subproblems"]
        x, y = ("dist", "speed") if wrong else ("speed", "dist")
        part["data"] = [{"id": "obs", "source_ref": "data/cars.csv", "fields": {"x": x, "y": y}}]
        read, estimate = part["operators"]
        read.update(inputs={"source": "data/cars.csv"}, parameters={})
        estimate["inputs"] = {"x": f"table.{x}", "y": f"table.{y}"}
    return scripted_model_reply(reply, kwargs)


class SampleCars(line.OfflineRegression):
    async def chat(self, *, agent_name, history, **kwargs):
        if agent_name == "GuidanceDecomposerFacts":
            context = json.loads(history[1]["content"])
            blocks = context["input_catalog"]["blocks"]
            context["input_catalog"]["blocks"] = [next(b for b in blocks if "50 对观测" in b["text"])]
            history = [history[0], {**history[1], "content": json.dumps(context)}, *history[2:]]
        return await super().chat(agent_name=agent_name, history=history, **kwargs)


def submit(client, monkeypatch, name, *, wrong=False):
    target, model, alter = ((integer, SampleInteger, _integer_reply) if name == "cp_sat"
                             else (line, SampleCars, _cars_reply))
    monkeypatch.setattr(workflow, "LLM", model)
    monkeypatch.setattr(target, "scripted_model_reply", lambda r, k: alter(r, k, wrong=wrong))
    case = validate_case(CASES / name / "case.json")
    uploads = [{"filename": "question.txt", "purpose": "question_source"}]
    uploads.extend({"filename": a["file"], "purpose": "supplementary_data"} for a in case["attachments"])
    task = client.post("/api/tasks", json={"task_type": "guidance", "expect_files": True,
                                           "expected_uploads": uploads}).json()
    url = f"/api/tasks/{task['task_id']}"
    for row in uploads:
        file = CASES / name / row["filename"]
        sent = client.post(url + "/upload", data={"purpose": row["purpose"]}, files={"file": (file.name, file.read_bytes())})
        assert sent.status_code == 200
    result = run_task(client, task["task_id"])
    return url, result["data"], Path(task["work_dir"])


@pytest.mark.parametrize("name", ["cp_sat", "cars"])
def test_scope_changed_before_solving_cannot_be_published(client, monkeypatch, name):
    url, terminal, root = submit(client, monkeypatch, name, wrong=True)
    assert terminal["status"] == "blocked"
    registry = json.loads((root / "result_registry.json").read_bytes())
    assert not registry["verified_results"] and registry["blocked_results"]
    assert any(word in str(registry["blocked_results"]) for word in ("source", "原始限制", "predictor column"))


@pytest.mark.parametrize("name", ["cp_sat", "cars"])
def test_public_example_from_original_upload_to_external_digest(client, monkeypatch, tmp_path, name):
    url, terminal, root = submit(client, monkeypatch, name)
    assert terminal["status"] == "completed", terminal
    md = client.get(url + "/guidance.md")
    assert md.status_code == 200 and md.content == (root / "guidance.md").read_bytes()
    response = client.get(url + "/workspace.zip")
    assert response.status_code == 200
    target = tmp_path / "download.zip"
    target.write_bytes(response.content)
    digest = response.headers["X-Workspace-SHA256"]
    from scripts.check_public_case import verify_public_archive
    receipt = verify_public_archive(name, target, expected_sha256=digest)
    assert receipt["passed"] and receipt["external_digest_checked"], receipt
    assert receipt["case_id"] == name
    ref = receipt["independent"]
    if name == "cp_sat":
        assert ref == {"candidates": 3536, "feasible": 307, "optimum": 35,
                       "optimal_points": [[7, 3, 5]], "slacks": [0, 4, 26]}
    else:
        assert ref["pairs"] == 50
        assert ref["exact"] == {"intercept": "-301042/17125", "slope": "26937/6850"}
        assert ref["sse"] == "194429048/17125"
    assert not verify_public_archive("cars" if name == "cp_sat" else "cp_sat", target,
                                     expected_sha256=digest)["passed"]


@pytest.mark.parametrize("name", ["cp_sat", "cars"])
def test_sample_materials_are_never_an_authorization(name, tmp_path, monkeypatch):
    import asyncio
    from app.services.config_manager import config_manager
    from scripts import run_closeout, public_trials

    monkeypatch.setattr(config_manager, "get_effective_key", lambda *a: pytest.fail("unexpected credential lookup"))
    spec = CASES / name / "case.json"
    for root, error in [(tmp_path / "another", ValueError), (public_trials.SAMPLE_LIVE / name, RuntimeError)]:
        monkeypatch.setattr(run_closeout.sys, "argv",
                            ["runner", "--case", str(spec), "--root", str(root), "--live"])
        with pytest.raises(error, match="fixed|authorization"):
            asyncio.run(run_closeout.main())
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("change", [
    {"integrality": [0, 1, 1]}, {"objective": [3, 2, 1]}, {"objective_sense": "minimize"},
    {"constraint_upper": [50, 45, 36]}, {"constraint_upper": [50, 45, 38]},
    {"lower_bounds": [None, 0, 0]}, {"upper_bounds": [5, None, None]},
])
def test_independent_integer_audit_rejects_same_result_at_different_constraints(change):
    from scripts.check_public_case import cp_sat

    # Reordered columns, integer-scaled first inequality and unchanged claimed answer.
    model = {"variable_labels": ["z", "x", "y"], "integrality": [1, 1, 1],
             "lower_bounds": [0] * 3, "upper_bounds": [None] * 3,
             "objective_sense": "maximize", "objective": [3, 2, 2],
             "matrix": [[3, 2, 7], [7, 3, -5], [-6, 5, 2]],
             "constraint_lower": [None] * 3, "constraint_upper": [50, 45, 37]}
    solution = {"decision_values": {"x": 7, "y": 3, "z": 5}, "objective_value": 35, "compiled_model": model}
    assert cp_sat(solution)["feasible"] == 307
    with pytest.raises(ValueError):
        cp_sat({**solution, "compiled_model": {**model, **change}})
