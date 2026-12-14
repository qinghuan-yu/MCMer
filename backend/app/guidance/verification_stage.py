"""Guidance 职责边界：verification_stage。"""

from __future__ import annotations

import hashlib
from pathlib import Path

from app.artifacts.evidence_profile import uploaded_file_digests
from app.guidance.artifacts import current_report_format
from app.guidance.contracts import ModelAdequacyLayer, ProblemSpec, VerificationLayer, VerificationReport
from app.guidance.evidence_consistency import registered_result_source_ids
from app.guidance.model_ir_compiler import ExecutionPlan, ModelIRCompiler
from app.guidance.model_ir_semantics import validate_model_fact_coverage
from app.guidance.model_review_contracts import ApprovedModelIR
from app.guidance.model_review_validation import assess_mathematical_review
from app.guidance.model_validation.contracts import walk_mappings
from app.guidance.model_validation.regression import line_coefficient_projections
from app.guidance.model_validators import (
    build_default_model_validator_registry, solution_family, validate_output_identity, validate_solution_reference,
)
from app.guidance.operator_catalog import compilation_registry
from app.guidance.operator_execution import OperatorExecutionManifest
from app.guidance.output_references import artifact_field, split_output_reference, supporting_output_ref
from app.guidance.recovery import (
    canonical_digest, file_snapshots, generated_figure_paths, model_source_snapshots,
)
from app.guidance.stage_io import (
    _read_json,
    _required_input,
    _write_model,
)


class ResultVerificationStage:
    """Verify the operator execution graph without inferring model adequacy."""

    async def run(
        self,
        *,
        task_id: str,
        task: dict,
        input_path: Path | None,
        output_path: Path,
    ) -> Path:
        report = self.assess(_required_input(input_path), output_path.parent)
        _write_model(output_path, report)
        return output_path

    @staticmethod
    def assess(input_path: Path, root: Path) -> VerificationReport:
        manifest = OperatorExecutionManifest.model_validate_json(
            input_path.read_text(encoding="utf-8")
        )
        approved = ApprovedModelIR.model_validate_json(
            (root / "approved_model_ir.json").read_text(encoding="utf-8")
        )
        plan_path = root / manifest.execution_plan_ref
        execution_plan = (
            ExecutionPlan.model_validate_json(plan_path.read_text(encoding="utf-8"))
            if plan_path.is_file() else None
        )
        parameters = _read_json(root / "parameter_registry.json")
        results = _read_json(root / "result_registry.json")
        figure_registry = _read_json(root / "figure_registry.json")

        execution_issues: list[str] = []
        if execution_plan is None:
            execution_issues.append("no compiled execution plan is registered")
        if manifest.model_sha256 != canonical_digest(approved.approved_model_ir):
            execution_issues.append("execution model snapshot does not match the current approved model")
        if manifest.source_files_sha256 != model_source_snapshots(root, approved.approved_model_ir):
            execution_issues.append("execution source files changed after calculation")
        if manifest.input_files_sha256 != file_snapshots(root, manifest.input_files_sha256):
            execution_issues.append("execution input files changed after calculation")
        required_outputs = {
            "parameter_registry.json", "result_registry.json", "figure_registry.json", "notebook.ipynb",
            *generated_figure_paths(figure_registry), *manifest.output_files_sha256,
        }
        output_snapshots = file_snapshots(root, required_outputs)
        if manifest.output_files_sha256 != output_snapshots or any(value is None for value in output_snapshots.values()):
            execution_issues.append("execution output snapshots are incomplete, changed or missing after calculation")
        if manifest.status not in {"passed", "partial"}:
            execution_issues.append(f"operator execution status is {manifest.status}")
        missing = [
            path for path in manifest.generated_files if not (root / path).is_file()
        ]
        if missing:
            execution_issues.append(f"missing generated files: {', '.join(missing)}")
        plan_hash = hashlib.sha256(
            execution_plan.model_dump_json().encode("utf-8")
        ).hexdigest() if execution_plan is not None else ""
        if plan_hash != manifest.execution_plan_sha256:
            execution_issues.append("execution plan hash does not match manifest")
        problem_path = root / "problem_spec.json"
        problem_spec = ProblemSpec.model_validate_json(problem_path.read_bytes()) if problem_path.is_file() else None
        plan_nodes = execution_plan.graph.nodes if execution_plan is not None else []
        # File digests alone cannot detect a plan and a result altered together.
        # Only a bound review can authorize publication. Recompile without executing any operator.
        if execution_plan is not None and approved.review_binding is not None:
            try:
                _check_reviewed_plan(root, approved, problem_spec, execution_plan, manifest)
            except (OSError, TypeError, ValueError, KeyError, ArithmeticError) as exc:
                execution_issues.append(f"cannot confirm execution against the approved model: {exc}")
                plan_nodes = []
        expected_node_ids = [node.node_id for node in plan_nodes]
        if manifest.status == "partial":
            executed = set(manifest.executed_node_ids)
            ordered_executed = [
                node.node_id
                for node in plan_nodes
                if node.node_id in executed
            ]
            # Every recorded node must have its entire dependency chain.
            # Independent failed nodes in the same subproblem need not have run.
            dependencies = {dep for node in plan_nodes if node.node_id in executed for dep in node.dependencies}
            if (
                not results.get("verified_results") or not results.get("blocked_results")
                or manifest.executed_node_ids != ordered_executed
                or not dependencies.issubset(executed)
            ):
                execution_issues.append("executed node IDs do not match execution plan order")
        elif manifest.executed_node_ids != expected_node_ids:
            execution_issues.append("executed node IDs do not match execution plan order")

        referenced_ids: dict[str, set[str]] = {}
        for result in results.get("verified_results") or []:
            if isinstance(result, dict) and isinstance(result.get("evidence_ids"), list):
                referenced_ids.setdefault(str(result.get("subproblem_id") or ""), set()).update(
                    map(str, result["evidence_ids"])
                )
        source_ids, source_issues = registered_result_source_ids(
            root, approved.approved_model_ir, referenced_ids=referenced_ids,
        )
        evidence_issues, figures = _operator_evidence_issues(
            root=root,
            executed_node_ids=set(manifest.executed_node_ids),
            parameter_registry=parameters,
            result_registry=results,
            figure_registry=figure_registry,
            source_ids_by_subproblem=source_ids,
            nodes_by_subproblem={
                part.subproblem_id: set(part.execution_node_ids) & set(manifest.executed_node_ids)
                for part in approved.approved_model_ir.subproblems if part.execution_status == "solvable"
            },
        )
        projection_issues, support, solutions = _verify_answer_outputs(approved, manifest, plan_nodes, results, root)
        evidence_issues = [*source_issues, *evidence_issues, *projection_issues]
        coverage_issues = _blocked_result_issues(results)
        model_adequacy = _assess_model_adequacy(
            approved, results, problem_spec=problem_spec,
            mathematical_review=assess_mathematical_review(approved, root=root, problem_spec=problem_spec),
            supporting_values=support if not (execution_issues or evidence_issues) else {},
            solutions=solutions if not (execution_issues or evidence_issues) else {},
        )
        if execution_issues or evidence_issues:
            model_adequacy["numerical_validation"]["status"] = "blocked"
            model_adequacy["numerical_validation"]["baseline_comparisons"] = []
            model_adequacy["numerical_validation"]["reasons"].append(
                "numerical validation is blocked until execution and evidence layers pass"
            )
            model_adequacy = ModelAdequacyLayer.model_validate(model_adequacy).model_dump()

        report = VerificationReport(
            model_id=manifest.model_id,
            coverage_status=(
                "blocked" if results.get("blocked_results") and not results.get("verified_results") else "partial"
                if approved.review_status == "partial" or results.get("blocked_results")
                else "complete"
            ),
            execution_verified={
                "status": "passed" if not execution_issues else "failed",
                "reasons": execution_issues or ["execution plan hash and node coverage verified"],
                "evidence_refs": [manifest.execution_plan_ref, input_path.name],
            },
            evidence_supported={
                "status": (
                    "blocked" if execution_issues else "passed" if not evidence_issues else "failed"
                ),
                "reasons": evidence_issues or ["registered outputs trace to executed nodes and any cited sources are verified"],
                "evidence_refs": [
                    "parameter_registry.json",
                    "result_registry.json",
                    "figure_registry.json",
                ],
            },
            model_adequate=model_adequacy,
            counterevidence_records=_build_counterevidence_records(approved),
            input_checks=[{
                "status": "passed" if not missing else "failed",
                "checked_files": manifest.generated_files,
                "missing_files": missing,
            }],
            blocking_issues=[*execution_issues, *evidence_issues, *coverage_issues],
            artifact_refs={
                "approved_model": "approved_model_ir.json",
                "model_review": approved.review_ref,
                **(
                    {"revision_request": approved.revision_request_ref}
                    if approved.revision_request_ref is not None
                    else {}
                ),
                "execution_manifest": input_path.name,
                "execution_plan": manifest.execution_plan_ref,
                "parameter_registry": "parameter_registry.json",
                "result_registry": "result_registry.json",
                "figure_registry": "figure_registry.json",
                "figures": figures,
            },
        )
        return report


def _check_reviewed_plan(root, approved, problem_spec, plan, manifest):
    registry = compilation_registry(plan.operator_contract_sha256)
    profile = _read_json(root / "evidence_profile.json")
    rebuilt = ModelIRCompiler(registry=registry).compile(
        approved.approved_model_ir, model_ir_ref="approved_model_ir.json#approved_model_ir",
        problem_spec=problem_spec, evidence_profile=profile,
    )
    if rebuilt.execution_plan is None or canonical_digest(rebuilt.execution_plan) != canonical_digest(plan):
        raise ValueError("execution plan differs from recompilation")
    uploads = uploaded_file_digests(profile)
    for node in plan.graph.nodes:
        if node.node_id not in manifest.executed_node_ids:
            continue
        for port in registry.get(node.operator_id).file_inputs:
            name = node.inputs[port]
            if name not in uploads or uploads[name] != manifest.input_files_sha256.get(name):
                raise ValueError(f"missing or changed uploaded data snapshot for {name}")


def _verify_answer_outputs(approved, manifest, plan_nodes, results, root):
    """Bind each field to its approved answer, executed output, and full output digest."""
    rows = results.get("verified_results") or []
    subs = {part.subproblem_id: part for part in approved.approved_model_ir.subproblems
            if part.execution_status == "solvable"}
    owners = {(node.subproblem_id, alias): node.node_id for node in plan_nodes
              if node.node_id in manifest.executed_node_ids for alias in node.outputs}
    declared = {(sid, answer.id): answer for sid, part in subs.items() for answer in part.final_answers}
    nodes = {n.node_id: n for n in plan_nodes}
    coefficient_fields = line_coefficient_projections(plan_nodes)
    validators = build_default_model_validator_registry()
    solutions, seen = {}, {}

    def verify_solution(sid, identifier, value):
        node = nodes[identifier]
        validate_output_identity(node, value)
        family = solution_family(node)
        if not family:
            return
        if family not in subs[sid].validation.model_families:
            raise ValueError(f"solution node {identifier} has no declared {family} verification")
        digest = canonical_digest(value)
        if identifier in seen:
            if seen[identifier] != digest:
                raise ValueError(f"conflicting registered outputs for solution node {identifier}")
            return
        try:
            assessment = validators.assess_solution(
                root=root, model=approved.approved_model_ir, nodes=plan_nodes, node=node, value=value,
            )
        except (ValueError, ArithmeticError, KeyError, TypeError, AttributeError, OSError) as exc:
            raise ValueError(f"cannot verify solution {identifier}: {exc}") from exc
        seen[identifier] = digest
        solutions.setdefault((sid, family), {})[identifier] = assessment

    internal = results.get("supporting_outputs", {})
    if not isinstance(internal, dict) or any(not isinstance(v, dict) for v in internal.values()):
        return ["malformed supporting_outputs in result registry"], {}, {}
    references = {supporting_output_ref(sid, output) for sid, group in internal.items() for output in group}
    by_id = {row["id"]: row for row in rows if isinstance(row, dict)
             and isinstance(row.get("id"), str) and isinstance(row.get("subproblem_id"), str)}
    issues, support = [], {}
    try:
        current_report_format(results)
    except ValueError as exc:
        issues.append(str(exc))
    if len(by_id) != len(rows):
        issues.append("registered answers must have distinct result IDs")
    if manifest.status in {"passed", "partial"}:
        accounted = {(row["subproblem_id"], row["id"])
                     for row in [*by_id.values(), *(results.get("blocked_results") or [])]
                     if isinstance(row, dict) and isinstance(row.get("id"), str)
                     and isinstance(row.get("subproblem_id"), str)}
        if declared.keys() - accounted:
            issues.append("approved answers are missing from both verified and blocked results")
    used_outputs = set()
    for row in by_id.values():
        sid, identifier = row.get("subproblem_id"), row.get("id")
        answer = declared.get((sid, identifier))
        if answer is None:
            issues.append(f"result {identifier} is not an approved answer in {sid}")
            continue
        try:
            source, field = split_output_reference(answer.value_ref, subs[sid].output_producers)
            node = owners.get((sid, source))
            if not node or node != row.get("source_node") or node != subs[sid].output_producers[source]:
                raise ValueError("source node does not own the executed output")
            if row.get("evidence_ids") != answer.evidence_ids or row.get("status") != answer.status:
                raise ValueError("answer differs from approved evidence or claim status")
            validate_solution_reference(node, answer.evidence_ids, nodes)
            if node in coefficient_fields:
                source, field = coefficient_fields[node]
                producer = owners.get((sid, source))
                if not producer or producer != subs[sid].output_producers.get(source):
                    raise ValueError("coefficient lacks an executed fit in the same subproblem")
                validate_solution_reference(producer, answer.evidence_ids, nodes)
                node = producer
            if not field:
                if "support_ref" in row or "value_ref" in row:
                    raise ValueError("whole output unexpectedly declares a field projection")
                verify_solution(sid, node, row["value"])
                continue
            reference = row.get("support_ref")
            if row.get("value_ref") != f"{source}.{field}" or not isinstance(reference, str):
                raise ValueError("missing or incorrect approved output field")
            if reference == supporting_output_ref(sid, source):
                backing = internal.get(sid, {}).get(source)
            else:
                name = reference.removeprefix("result_registry.json#")
                whole = declared.get((sid, name))
                if reference != f"result_registry.json#{name}" or whole is None or whole.value_ref != source:
                    raise ValueError("invalid supporting result reference")
                backing = by_id.get(name)
                if not backing or backing.get("subproblem_id") != sid:
                    raise ValueError("supporting answer is outside this subproblem")
            if not isinstance(backing, dict) or backing.get("source_node") != node or "value" not in backing:
                raise ValueError("missing supporting output of the executed node")
            value = backing["value"]
            if canonical_digest(value) != manifest.output_value_sha256.get(reference):
                raise ValueError("supporting output differs from the executed value digest")
            if "value" not in row or canonical_digest(artifact_field(value, field)) != canonical_digest(row["value"]):
                raise ValueError("answer differs from the specified output field")
            validate_output_identity(nodes[node], row["value"], projected=True)
            verify_solution(sid, node, value)
            used_outputs.add(reference)
            if reference in references and isinstance(value, dict):
                support.setdefault(sid, {})[reference] = value
        except (TypeError, ValueError, KeyError) as exc:
            issues.append(f"result {identifier}: {exc}")
    if used_outputs != set(manifest.output_value_sha256) or references - used_outputs:
        issues.append("supporting output references differ from the verified projections")
    return issues, support, solutions

def _blocked_result_issues(result_registry: dict) -> list[str]:
    blocked_results = result_registry.get("blocked_results")
    if not isinstance(blocked_results, list):
        return []

    issues: list[str] = []
    for item in blocked_results:
        if not isinstance(item, dict):
            continue
        subproblem_id = str(item.get("subproblem_id") or item.get("id") or "unknown")
        reason = str(item.get("reason") or item.get("message") or "result unavailable")
        recovery_action = str(item.get("recovery_action") or "").strip()
        issue = f"subproblem {subproblem_id} blocked: {reason}"
        if recovery_action:
            issue += f"; recovery: {recovery_action}"
        issues.append(issue)
    return issues

def _assess_model_adequacy(
    approved: ApprovedModelIR,
    result_registry: dict,
    *,
    problem_spec: ProblemSpec | None,
    mathematical_review: VerificationLayer,
    supporting_values: dict | None = None,
    solutions: dict | None = None,
) -> dict:
    return ModelAdequacyLayer(
        source_coverage=_assess_source_coverage(approved, problem_spec),
        mathematical_review=mathematical_review,
        numerical_validation=_assess_numerical_validation(approved, result_registry, supporting_values, solutions),
    ).model_dump()


def _assess_source_coverage(
    approved: ApprovedModelIR,
    problem_spec: ProblemSpec | None,
) -> dict:
    if problem_spec is None or not problem_spec.locked_facts:
        return {
            "status": "not_assessed",
            "reasons": ["no ProblemSpec with locked source facts was registered"],
        }
    try:
        expected_ids = {item.id for item in problem_spec.subproblems}
        modeled_ids = {item.subproblem_id for item in approved.approved_model_ir.subproblems}
        if expected_ids != modeled_ids:
            raise ValueError("ProblemSpec and approved model subproblem IDs do not match")
        validate_model_fact_coverage(problem_spec, approved.approved_model_ir)
    except ValueError as exc:
        status, reasons = "failed", [str(exc)]
    else:
        status, reasons = "passed", [
            "required fact IDs and model paths are covered for executable subproblems; "
            "this checks references, not mathematical equivalence"
        ]
    return {
        "status": status,
        "reasons": reasons,
        "evidence_refs": ["problem_spec.json", "approved_model_ir.json"],
    }


def _assess_numerical_validation(
    approved: ApprovedModelIR,
    result_registry: dict,
    supporting_values: dict | None = None,
    solutions: dict | None = None,
) -> dict:
    registry = build_default_model_validator_registry()
    verified_results = result_registry.get("verified_results")
    if not isinstance(verified_results, list):
        verified_results = []

    candidate_roles: set[str] = set()
    checks: dict[str, str] = {}
    reasons: list[str] = []
    evidence_refs: list[str] = []
    baseline_comparisons: list[dict] = []
    family_statuses: list[str] = []

    blocked_subproblem_ids = {
        str(item.get("subproblem_id") or "")
        for item in (result_registry.get("blocked_results") or [])
        if isinstance(item, dict) and item.get("subproblem_id")
    }

    for subproblem in approved.approved_model_ir.subproblems:
        if subproblem.execution_status != "solvable":
            continue
        subproblem_results = [
            result
            for result in verified_results
            if isinstance(result, dict)
            and result.get("id")
            and result.get("subproblem_id") == subproblem.subproblem_id
        ]
        if not subproblem_results and subproblem.subproblem_id in blocked_subproblem_ids:
            continue
        roles = {candidate.role for candidate in subproblem.candidate_models}
        candidate_roles.update(roles)
        evidence = []
        source_refs: dict[int, str] = {}
        registered = [(f"result_registry.json#{result['id']}", result.get("value")) for result in subproblem_results]
        for reference, value in [*registered, *(supporting_values or {}).get(subproblem.subproblem_id, {}).items()]:
            if reference not in evidence_refs:
                evidence_refs.append(reference)
            if isinstance(value, dict):
                evidence.append(value)
                for node in walk_mappings([value]):
                    source_refs.setdefault(id(node), reference)

        assessments = {}
        for family in subproblem.validation.model_families:
            prefix = f"{subproblem.subproblem_id}.{family}"
            by_node = (solutions or {}).get((subproblem.subproblem_id, family), {})
            if by_node:
                for node_id, assessment in sorted(by_node.items()):
                    key = prefix if len(by_node) == 1 else f"{prefix}.{node_id}"
                    assessments[key] = assessment
            else:
                assessments[prefix] = registry.assess(family=family, candidate_roles=roles, evidence=evidence)
        for prefix, assessment in assessments.items():
            family_statuses.append(assessment.status)
            for name, check in assessment.checks.items():
                check_ref = f"{prefix}.{name}"
                checks[check_ref] = check.status
                for measurement in check.baseline_measurements:
                    baseline_comparisons.append({
                        **measurement.model_dump(),
                        "check_ref": check_ref,
                        "evidence_ref": check.comparison_source(source_refs),
                    })
            if assessment.reasons:
                reasons.extend(
                    f"{prefix}: {reason}" for reason in assessment.reasons
                )

    if family_statuses and all(status == "passed" for status in family_statuses):
        status = "passed"
        reasons.append("all declared numerical validators passed for the supplied model")
    elif "failed" in family_statuses:
        status = "failed"
    else:
        status = "not_assessed"
        if not reasons:
            reasons.append("no assessable model-family evidence was registered")

    return {
        "status": status,
        "candidate_roles": sorted(candidate_roles) or ["alternative"],
        "checks": checks,
        "baseline_comparisons": baseline_comparisons,
        "reasons": reasons,
        "evidence_refs": evidence_refs or ["approved_model_ir.json"],
    }

def _build_counterevidence_records(approved: ApprovedModelIR) -> list[dict]:
    # Family validators compare concrete measurements. Their results do not identify
    # a separately proposed candidate, even when that candidate has the baseline role.
    return [
        {
            "subproblem_id": subproblem.subproblem_id,
            "challenged_candidate_id": candidate.id,
            "status": "not_assessed",
            "exclusion_reason": "candidate-specific comparison evidence was not produced",
            "applicability_boundary": candidate.applicability_boundary,
            "check_refs": [],
            "evidence_refs": [],
        }
        for subproblem in approved.approved_model_ir.subproblems
        if subproblem.execution_status == "solvable"
        for candidate in subproblem.candidate_models
        if candidate.role != "recommended"
    ]

def _operator_evidence_issues(
    *,
    root: Path,
    executed_node_ids: set[str],
    parameter_registry: dict,
    result_registry: dict,
    figure_registry: dict,
    source_ids_by_subproblem: dict[str, set[str]],
    nodes_by_subproblem: dict[str, set[str]],
) -> tuple[list[str], list[dict]]:
    issues: list[str] = []
    parameters = parameter_registry.get("parameters")
    if not isinstance(parameters, list):
        issues.append("parameter_registry.parameters must be a list")
        parameters = []
    for parameter in parameters:
        if not isinstance(parameter, dict):
            issues.append("parameter registry contains a non-object entry")
            continue
        source_node = str(parameter.get("source_node") or "")
        if source_node not in executed_node_ids:
            issues.append(
                f"parameter {parameter.get('parameter_id')} has an unexecuted source node"
            )

    verified_results = result_registry.get("verified_results")
    blocked_results = result_registry.get("blocked_results")
    if not isinstance(verified_results, list):
        issues.append("result_registry.verified_results must be a list")
        verified_results = []
    if not isinstance(blocked_results, list):
        issues.append("result_registry.blocked_results must be a list")
    result_ids: set[str] = set()
    for result in verified_results:
        if not isinstance(result, dict):
            issues.append("result registry contains a non-object verified entry")
            continue
        result_id = str(result.get("id") or "")
        result_ids.add(result_id)
        source_node = str(result.get("source_node") or "")
        if source_node not in executed_node_ids:
            issues.append(f"result {result_id} has an unexecuted source node")
        evidence_ids = result.get("evidence_ids")
        if not isinstance(evidence_ids, list) or not evidence_ids:
            issues.append(f"result {result_id} has no evidence IDs")
        else:
            sid = str(result.get("subproblem_id") or "")
            allowed = nodes_by_subproblem.get(sid, set()) | source_ids_by_subproblem.get(sid, set())
            unknown = sorted(set(map(str, evidence_ids)) - allowed)
            if unknown:
                issues.append(
                    f"result {result_id} references unknown or unavailable evidence IDs: {', '.join(unknown)}"
                )

    figures = figure_registry.get("figures")
    if not isinstance(figures, list):
        issues.append("figure_registry.figures must be a list")
        figures = []
    for figure in figures:
        if not isinstance(figure, dict):
            issues.append("figure registry contains a non-object entry")
            continue
        path = str(figure.get("path") or "")
        if not path or not (root / path).is_file():
            issues.append(f"registered figure was not generated: {path or '<missing path>'}")
        linked_result_ids = figure.get("linked_result_ids")
        if not isinstance(linked_result_ids, list) or not linked_result_ids:
            issues.append(f"figure {path or '<missing path>'} has no linked result IDs")
            continue
        unknown_ids = set(map(str, linked_result_ids)) - result_ids
        if unknown_ids:
            issues.append(
                f"figure has invalid result IDs for {path}: {', '.join(sorted(unknown_ids))}"
            )

    return issues, [figure for figure in figures if isinstance(figure, dict)]
