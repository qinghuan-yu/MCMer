"""Verify an MCMer workspace ZIP offline. No notebook or packaged program is run."""
from __future__ import annotations

import argparse
from contextlib import redirect_stdout
from fractions import Fraction
import hashlib
import json
from pathlib import Path, PureWindowsPath
import shutil
import stat
import sys
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from app.artifacts.workspace_archive import (
    WorkspaceArchiveManifest, is_workspace_artifact, workspace_manifest,
)
from app.guidance.model_ir_compiler import ExecutionPlan
from app.guidance.model_review_contracts import ApprovedModelIR, ModelReviewSubmission
from app.guidance.recovery import canonical_digest


INVENTORY = "workspace_manifest.json"
MAX_FILES = 2048
MAX_BYTES = 256 * 1024 * 1024


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _read(path: Path) -> dict:
    data = json.loads(path.read_bytes(), object_pairs_hook=_unique_keys)
    if not isinstance(data, dict):
        raise ValueError(f"expected a JSON object in {path.name}")
    return data


def _members(z: ZipFile):
    entries = z.infolist()
    if len(entries) > MAX_FILES or sum(item.file_size for item in entries) > MAX_BYTES:
        raise ValueError("ZIP exceeds the offline verification limits")
    seen = set()
    for item in entries:
        name = item.filename
        if (name.casefold() in seen or name != item.orig_filename or "\\" in name or ":" in name
                or any(not part or part.endswith((" ", ".")) or PureWindowsPath(part).is_reserved()
                       for part in name.split("/"))
                or stat.S_ISLNK(item.external_attr >> 16) or item.flag_bits & 1
                or item.compress_type not in (ZIP_STORED, ZIP_DEFLATED)):
            raise ValueError(f"unsafe or duplicate ZIP entry: {name}")
        seen.add(name.casefold())
    return entries


def _unpack(z: ZipFile, root: Path) -> WorkspaceArchiveManifest:
    """Only materialize bounded, validated artifacts in a fresh private directory."""
    entries = _members(z)
    manifest = WorkspaceArchiveManifest.model_validate(
        json.loads(z.read(INVENTORY), object_pairs_hook=_unique_keys), strict=True,
    )
    if (manifest.task_status != "completed" or manifest.execution_status != "passed"
            or manifest.completeness_status != "complete" or manifest.missing_required_groups):
        raise ValueError("a completed task with a full execution record is required")
    records = {record.path: record for record in manifest.files}
    if (len(records) != len(manifest.files) or INVENTORY in records
            or set(records) | {INVENTORY} != {entry.filename for entry in entries}):
        raise ValueError("workspace file inventory does not match ZIP members")
    for entry in entries:
        name = entry.filename
        if name == INVENTORY:
            continue
        if not is_workspace_artifact(name):
            raise ValueError(f"unexpected workspace file: {name}")
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        count = 0
        with z.open(entry) as source, target.open("xb") as stream:
            for block in iter(lambda: source.read(1024 * 1024), b""):
                count += len(block)
                digest.update(block)
                stream.write(block)
        if count != records[name].size_bytes or digest.hexdigest() != records[name].sha256:
            raise ValueError(f"workspace size or SHA-256 mismatch: {name}")
        if target.suffix.lower() in {".xlsx", ".docx"}:
            with ZipFile(target) as nested:
                _members(nested)
    current = workspace_manifest(manifest.task_id, root, manifest.files, task_status=manifest.task_status)
    if current != manifest:
        raise ValueError("artifact groups or snapshots do not match the workspace manifest")
    return manifest


def original_input_paths(root: Path, manifest: WorkspaceArchiveManifest) -> set[str]:
    """Separate the three verified decision artifacts from the user's original file inventory."""
    from app.guidance.confirmation import CATALOG_COPY, CONDITIONS, CONFIRMATION, DECISION

    files = set(manifest.artifact_groups.original_inputs)
    if DECISION not in files:
        return files
    decision = CONFIRMATION.validate_python(_read(root / DECISION))
    originals = set(decision.source_files)
    generated = {CATALOG_COPY, CONDITIONS, DECISION}
    if originals & generated or files != originals | generated:
        raise ValueError("original and confirmed file inventories differ")
    return originals


def _check_inputs(root: Path, manifest: WorkspaceArchiveManifest) -> None:
    from app.guidance.confirmation import CATALOG_COPY, CONDITIONS, DECISION
    from app.services.source_ingest import QUESTION_SOURCE_EXTENSIONS, ingest_question_source

    originals = original_input_paths(root, manifest)
    catalogs = [("input_catalog.json", originals)]
    if DECISION in manifest.artifact_groups.original_inputs:
        catalogs = [(CATALOG_COPY, originals), ("input_catalog.json", {CONDITIONS})]
    for catalog_path, allowed in catalogs:
        catalog = _read(root / catalog_path)
        name = catalog["source_file"]
        if name not in allowed or Path(name).suffix.lower() not in QUESTION_SOURCE_EXTENSIONS:
            raise ValueError("question is not an original workspace input")
        with TemporaryDirectory() as directory:
            source = Path(directory) / name
            source.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(root / name, source)
            ingest_question_source(str(source), {"work_dir": directory})
            if _read(Path(directory) / "input_catalog.json") != catalog:
                raise ValueError(f"original question does not reproduce {catalog_path}")


def _check_publication(root: Path, manifest: WorkspaceArchiveManifest):
    from app.guidance.contracts import VerificationReport
    from app.guidance.renderer import render_verified_guidance
    from app.guidance.provenance import ReportOrigin
    from app.guidance.verification_stage import ResultVerificationStage

    _check_inputs(root, manifest)
    execution = _read(root / "execution_manifest.json")
    approved = ApprovedModelIR.model_validate(_read(root / "approved_model_ir.json"))
    submission = ModelReviewSubmission.model_validate(_read(root / "model_review_submission.json"))
    if (approved.review_status != "approved" or approved.review_ref != "model_review.json"
            or approved.model_ir_ref != "model_ir.json" or approved.revision_request_ref not in (None, "revision_request.json")
            or submission.model_ir_ref != approved.model_ir_ref
            or submission.revision_request_ref != approved.revision_request_ref
            or execution["execution_plan_ref"] != "execution_plan.json"):
        raise ValueError("unexpected model, review, or execution reference")
    if ("python" not in manifest.runtime_versions or "scipy" not in manifest.runtime_versions
            or not execution["output_files_sha256"].get("workspace_runtime.json")):
        raise ValueError("missing numerical runtime snapshot")
    audit = _read(root / "guidance_audit_report.json")
    if (audit["publication_status"] != "verified" or audit["status"] != "PASS" or audit["blocks"]
            or audit["guidance_sha256"] != manifest.guidance_sha256):
        raise ValueError("publication is unverified or the report changed")
    report = VerificationReport.model_validate(_read(root / "verification_report.json"))
    current = ResultVerificationStage.assess(root / "execution_manifest.json", root)
    if current != report or current.status != "verified" or current.coverage_status != "complete":
        raise ValueError(f"verification is stale or incomplete: {current.blocking_issues}")
    registry = _read(root / "result_registry.json")
    if not registry["verified_results"] or registry["blocked_results"]:
        raise ValueError("a complete set of verified answers is required")
    expected = render_verified_guidance(
        origin=ReportOrigin.load(root),
        approved_model=approved.model_dump(mode="json"), verification_report=current.model_dump(mode="json"),
        parameter_registry=_read(root / "parameter_registry.json"), result_registry=registry,
        execution_manifest=execution, problem_spec=_read(root / "problem_spec.json"),
    )
    if expected != (root / "guidance.md").read_text(encoding="utf-8"):
        raise ValueError("guidance.md differs from the verified results and evidence")
    return approved.approved_model_ir, registry


def _integer_result(root, model, node, solution):
    from app.guidance.model_validation.integer_proof import enumerate_optimum, integer_constraint_rows
    from app.guidance.model_validation.milp import check_milp_binding

    if node.parameters.get("indexed_model_template") is not None:
        raise ValueError("cannot independently reconstruct runtime-dependent integer coefficients")
    check_milp_binding(root=root, model=model, node=node, solution=solution)
    compiled = solution["compiled_model"]
    proof = enumerate_optimum(compiled, candidate=solution["x"])
    values = dict(zip(compiled["variable_labels"], solution["x"], strict=True))
    error = abs(Fraction(str(solution["objective_value"])) - proof.objective)
    if values != solution["decision_values"] or error > min(1, abs(proof.objective)) * Fraction(1, 10**8):
        raise ValueError("registered decisions or objective differ from the exact optimum")
    return {
        "decisions": {name: round(x) for name, x in values.items()}, "objective": str(proof.objective),
        "feasible_count": proof.feasible_count, "optimal_count": proof.optimal_count,
        "constraints": integer_constraint_rows(compiled, solution["x"]),
    }


def _normal_equations(fit, coefficients):
    """Exact first-order conditions and positive rank suffice for a unique OLS minimum."""
    x = [Fraction(str(v)) for v in fit["x"]]
    y = [Fraction(str(v)) for v in fit["observed"]]
    determinant = len(x) * sum(v*v for v in x) - sum(x)**2
    residuals = [target - coefficients["intercept"] - coefficients["slope"] * predictor
                 for predictor, target in zip(x, y, strict=True)]
    total = sum(residuals)
    moment = sum(v * r for v, r in zip(x, residuals, strict=True))
    if determinant <= 0 or total or moment:
        raise ValueError("original observations do not certify a unique least-squares minimum")
    return {"determinant": str(determinant), "sum_residuals": str(total), "sum_x_residuals": str(moment),
            "sse": str(sum(r*r for r in residuals))}


def _calculations(root, model, registry):
    from app.guidance.model_validation.regression import check_line_fit, is_descriptive_line
    from app.guidance.model_validators import solution_family

    plan = ExecutionPlan.model_validate(_read(root / "execution_plan.json"))
    results = registry["verified_results"]
    outputs = {}
    for row in results:
        if "support_ref" not in row:
            outputs.setdefault((row["subproblem_id"], row["source_node"]), []).append(row["value"])
    for sid, group in registry.get("supporting_outputs", {}).items():
        for support in group.values():
            outputs.setdefault((sid, support["source_node"]), []).append(support["value"])

    proofs = []
    for node in plan.graph.nodes:
        key = (node.subproblem_id, node.node_id)
        values = outputs.pop(key, [])
        # Unpublished diagnostics (e.g. an intercept-only baseline) have no
        # registered answer. A published unsupported result must still fail.
        if not values and solution_family(node) is None:
            continue
        if not values or len({canonical_digest(value) for value in values}) != 1:
            raise ValueError(f"missing or conflicting full solver output: {node.node_id}")
        if node.operator_id == "optimization.milp":
            details = _integer_result(root, model, node, values[0])
        elif node.operator_id == "optimization.cuboid_cut_sequence":
            from app.guidance.model_validation.cuboid import verify_solution
            verify_solution(root=root, model=model, node=node, value=values[0])
            scenarios = values[0]["scenarios"]
            details = {"order_count": values[0]["order_count"], "scenario_count": len(scenarios),
                       "minimum_at_start": [s["minimum_at_start"] for s in scenarios],
                       "ties": [t for s in scenarios for t in s["ties"]]}
        elif node.operator_id == "graph.shortest_path_max_flow":
            from app.guidance.confirmation import load_confirmation
            from app.guidance.route_model import RouteSheet

            record, sheet = load_confirmation(root)
            if record.model_id != model.model_id or not isinstance(sheet, RouteSheet):
                raise ValueError("no approved route data for graph output")
            route = sheet.verify(values[0])
            details = {"path": route["path"], "distance": route["total"], "unit": route["unit"],
                       "edge_rows": [leg["row"] for leg in route["legs"]]}
        elif node.operator_id == "science.numpy_steps":
            from app.guidance.model_validation.science import check_science

            details = check_science(root=root, model=model, nodes=plan.graph.nodes, node=node, value=values[0])
        elif node.operator_id == "regression.additive_formula":
            from app.guidance.model_validation.formula import check_formula

            details = check_formula(root=root, model=model, nodes=plan.graph.nodes, node=node, value=values[0])
        elif is_descriptive_line(node):
            fit = values[0]
            reference = check_line_fit(root=root, nodes=plan.graph.nodes, node=node, fit=fit)
            details = {"coefficients": {key: str(v) for key, v in reference.items()}, "observations": len(fit["x"]),
                       "normal_equations": _normal_equations(fit, reference)}
        else:
            raise ValueError(f"cannot independently recalculate results of {node.operator_id}")
        proofs.append({"subproblem_id": node.subproblem_id, "node_id": node.node_id,
                       "operator_id": node.operator_id, **details})
    if outputs or not proofs:
        raise ValueError("missing or unbound solver evidence")
    return proofs


def verify_workspace(path: Path, *, expected_sha256: str | None = None, check_case=None) -> dict:
    receipt = {"passed": False, "external_digest_checked": False}
    try:
        with Path(path).open("rb") as stream:
            if stream.seek(0, 2) > MAX_BYTES:
                raise ValueError("ZIP exceeds the offline verification limits")
            stream.seek(0)
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
            receipt["archive_sha256"] = digest
            if expected_sha256 is not None:
                if digest != expected_sha256.lower():
                    raise ValueError("download SHA-256 does not match the external digest")
                receipt["external_digest_checked"] = True
            with TemporaryDirectory() as directory:
                root = Path(directory)
                with ZipFile(stream) as archive:
                    manifest = _unpack(archive, root)
                receipt.update(task_id=manifest.task_id, task_status=manifest.task_status,
                               files_checked=len(manifest.files), guidance_sha256=manifest.guidance_sha256)
                model, results = _check_publication(root, manifest)
                calculations = _calculations(root, model, results)
                from app.guidance.calculation_tools import TRACE, check_receipt
                from app.guidance.confirmation import ToolConfirmation, load_confirmation
                if (root/TRACE).exists() and not model.model_id.startswith("confirmed_"):
                    raise ValueError("unexpected tool receipt without an approved plan")
                if model.model_id.startswith("confirmed_"):
                    record, _ = load_confirmation(root)
                    if record.task_id != manifest.task_id:
                        raise ValueError("confirmation belongs to a different task")
                    if isinstance(record, ToolConfirmation):
                        receipt["tool_call"] = check_receipt(root, record)
                    elif (root/TRACE).exists():
                        raise ValueError("unexpected tool receipt without authorization")
                    receipt["confirmed_model"] = {"kind": record.draft.kind, "edited": record.edited,
                                                  "proposal_origin": record.proposal_origin, "scope": record.note}
                if check_case is not None:
                    receipt["public_case"] = check_case(root, manifest, results)
                receipt.update(passed=True, calculations=calculations,
                               scope="Recalculated registered answers from inputs and model. Unpublished diagnostics and natural-language equivalence are not certified.")
    except Exception as error:
        # Corrupt packages and unavailable verification dependencies both fail closed.
        receipt["reason"] = f"{type(error).__name__}: {error}"[:1000]
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--sha256", help="SHA-256 saved separately from the X-Workspace-SHA256 download header")
    args = parser.parse_args()
    with redirect_stdout(sys.stderr):
        receipt = verify_workspace(args.archive, expected_sha256=args.sha256)
    print(json.dumps(receipt, ensure_ascii=True, allow_nan=False, indent=2))
    return 0 if receipt["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
