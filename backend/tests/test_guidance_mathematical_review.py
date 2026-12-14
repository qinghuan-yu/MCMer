import asyncio
import json
from pathlib import Path

import pytest

from app.guidance.contracts import VerificationReport
from source_preflight_fixtures import write_source_preflight
from app.guidance.model_review_contracts import ModelIRReview, ModelReviewSubmission
from app.guidance.stages import ModelReviewStage
from app.guidance.verification_stage import ResultVerificationStage
from test_guidance_mathematical_adequacy import _inventory_case


def _review_payload(model) -> dict:
    subproblem = model.subproblems[0]
    prefix = "/execution_components/0/model"
    checks = [
        ("stock_balance", [f"{prefix}/constraints/3", f"{prefix}/constraints/4"],
         "Initial inventory is five minus demand, loss and maintenance; later inventory adds commissioned purchases and deducts those outflows."),
        ("delivery_delay", [f"{prefix}/constraints/6"],
         "Commissioned units in t equal purchases in t-1, with no initial commissioned units."),
        ("setup_activity", [f"{prefix}/constraints/9"],
         "purchase[t] <= 20 * setup[t], and binary setup is charged in the objective."),
        ("$objective", [f"{prefix}/objective"],
         "The objective sums acquisition tiers, setup activities and remaining inventory costs over every period."),
        ("$formulation", [f"{prefix}/variables/0", f"{prefix}/constraints/3", f"{prefix}/constraints/4"],
         "Integer purchases and inventories, initial conditions and transitions account for all stock; the horizon and one-period delivery are explicit."),
    ]
    return {
        "model_id": model.model_id,
        "subproblem_reviews": [{
            "subproblem_id": subproblem.subproblem_id,
            "status": "approved",
            "assumption_checks": [],
            "mathematical_checks": [{
                "requirement_id": requirement,
                "status": "passed",
                "model_paths": paths,
                "rationale": rationale,
            } for requirement, paths, rationale in checks],
        }],
    }


class CorrespondenceReviewer:
    def __init__(self, alter=None):
        self.alter = alter

    async def review(self, *, model_ir, **kwargs):
        payload = _review_payload(model_ir)
        if self.alter:
            self.alter(payload)
        return ModelIRReview.model_validate(payload)


def _review_case(root: Path, alter=None, *, include_tables=True) -> VerificationReport:
    from docx import Document
    from app.artifacts.evidence_profile import build_evidence_profile
    from app.artifacts.input_catalog import build_input_catalog

    spec, model = _inventory_case("original")
    # Use fixed source rows, independent of the model. The former test compiled
    # the inventory directly with no static evidence for its ten parameters.
    source = root / "question.docx"
    document = Document()
    for index, fact in enumerate(spec.locked_facts, 1):
        document.add_paragraph(fact.statement)
        fact.source_refs = [f"{source.name}#paragraph-{index}"]
    tables = (
        [["period", "demand", "loss", "maintenance", "initial_stock"],
         ["p0", 2, 1, 0, 5], ["p1", 4, 0, 1, ""], ["p2", 3, 1, 0, ""]],
        [["parameter", "value"], ["tier_one_cost", 2], ["tier_two_cost", 5], ["setup_cost", 1],
         ["holding_cost", 0.5], ["tier_capacity", 2], ["setup_capacity", 20]],
    )
    for rows in tables if include_tables else ():
        table = document.add_table(rows=0, cols=len(rows[0]))
        for values in rows:
            for cell, value in zip(table.add_row().cells, values, strict=True):
                cell.text = str(value)
    document.save(source)
    build_input_catalog(source, work_dir=root, extracted_text="")
    build_evidence_profile(root)
    write_source_preflight(root, spec)
    serialized = model.model_dump_json(indent=2).replace("input_catalog.json#table-", "question.docx#table-")
    (root / "model_ir.json").write_text(serialized, encoding="utf-8")
    submission = root / "model_review_submission.json"
    submission.write_text(
        ModelReviewSubmission(model_ir_ref="model_ir.json").model_dump_json(), encoding="utf-8",
    )
    asyncio.run(ModelReviewStage(reviewer=CorrespondenceReviewer(alter)).run(
        task_id="mathematical-review", task={}, input_path=submission,
        output_path=root / "approved_model_ir.json",
    ))
    from app.guidance.model_ir_compiler import ModelIRCompiler
    from app.guidance.operator_catalog import build_default_operator_registry
    from app.guidance.operator_execution import OperatorGraphExecutor
    from app.guidance.stages import CalculationStage

    registry = build_default_operator_registry()
    stage = CalculationStage(compiler=ModelIRCompiler(registry=registry), executor=OperatorGraphExecutor(registry=registry))
    asyncio.run(stage.run(
        task_id="mathematical-review", task={}, input_path=root / "approved_model_ir.json",
        output_path=root / "execution_manifest.json",
    ))
    return _verify(root)


def _verify(root: Path) -> VerificationReport:
    output = asyncio.run(ResultVerificationStage().run(
        task_id="mathematical-review", task={},
        input_path=root / "execution_manifest.json", output_path=root / "verification_report.json",
    ))
    return VerificationReport.model_validate_json(output.read_text(encoding="utf-8"))


def test_independent_correspondence_survives_review_stage_and_verification(tmp_path: Path) -> None:
    report = _review_case(tmp_path)
    assert report.model_adequate.mathematical_review.status == "passed"
    assert report.model_adequate.numerical_validation.status == "passed"
    assert report.status == "verified"
    assert any("model_review.json" in ref for ref in report.model_adequate.mathematical_review.evidence_refs)


@pytest.mark.parametrize("artifact", ["model_ir.json", "approved_model_ir.json", "problem_spec.json", "model_review.json", "evidence_profile.json", "input_catalog.json"])
def test_review_does_not_survive_changes_to_its_evidence_snapshot(tmp_path: Path, artifact: str) -> None:
    _review_case(tmp_path)
    path = tmp_path / artifact
    document = json.loads(path.read_text(encoding="utf-8"))
    if artifact == "model_ir.json":
        document["subproblems"][0]["objective"] += " Changed objective."
    elif artifact == "approved_model_ir.json":
        document["approved_model_ir"]["subproblems"][0]["objective"] += " Changed projection."
    elif artifact == "problem_spec.json":
        document["locked_facts"][0]["value"] = 6
    elif artifact == "model_review.json":
        document["subproblem_reviews"][0]["mathematical_checks"][0]["rationale"] += " Changed claim."
    elif artifact == "evidence_profile.json":
        document["evidence"] = [{
            "evidence_id": "changed", "kind": "uploaded_file", "source_ref": "data/new.txt",
            "source_file": "data/new.txt", "sha256": "0" * 64, "size_bytes": 1,
        }]
    else:
        document["blocks"][0]["text"] += " Initial stock changed to six."
    path.write_text(json.dumps(document), encoding="utf-8")
    report = _verify(tmp_path)
    assert report.model_adequate.mathematical_review.status == "not_assessed"
    assert report.status != "verified"


def test_missing_correspondence_is_unassessed_even_with_review_binding(tmp_path: Path) -> None:
    report = _review_case(tmp_path, lambda data: data["subproblem_reviews"][0]["mathematical_checks"].pop())
    assert report.model_adequate.mathematical_review.status == "not_assessed"
    assert report.status == "partial"


def test_approved_inventory_without_its_source_tables_cannot_publish(tmp_path):
    report = _review_case(tmp_path, include_tables=False)
    assert report.status == "blocked"
    compilation = json.loads((tmp_path / "compilation_result.json").read_bytes())
    assert "indexed_parameter_evidence_mismatch" in {d["code"] for d in compilation["diagnostics"]}
    assert not json.loads((tmp_path / "result_registry.json").read_bytes())["verified_results"]


def test_missing_source_snapshot_is_not_silently_rebuilt_during_verification(tmp_path: Path) -> None:
    _review_case(tmp_path)
    (tmp_path / "evidence_profile.json").unlink()
    report = _verify(tmp_path)
    assert report.model_adequate.mathematical_review.status == "not_assessed"
    assert not (tmp_path / "evidence_profile.json").exists()


def test_json_formatting_does_not_invalidate_review_snapshot(tmp_path: Path) -> None:
    _review_case(tmp_path)
    path = tmp_path / "model_ir.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps(document, sort_keys=True, indent=4), encoding="utf-8")
    assert _verify(tmp_path).model_adequate.mathematical_review.status == "passed"


@pytest.mark.parametrize("defect", ["failed", "unknown_requirement", "missing_path", "cross_subproblem", "duplicate"])
def test_invalid_or_rejected_correspondence_cannot_approve_execution(tmp_path: Path, defect: str) -> None:
    def alter(data):
        checks = data["subproblem_reviews"][0]["mathematical_checks"]
        if defect == "failed":
            checks[0]["status"] = "failed"
        elif defect == "unknown_requirement":
            checks[0]["requirement_id"] = "another_subproblem_fact"
        elif defect == "missing_path":
            checks[0]["model_paths"] = ["/execution_components/0/model/constraints/999"]
        elif defect == "cross_subproblem":
            checks[0]["model_paths"] = ["/subproblems/1/execution_components/0"]
        else:
            checks.append(checks[0].copy())

    with pytest.raises(ValueError, match="mathematical"):
        _review_case(tmp_path, alter)
