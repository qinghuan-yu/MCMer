"""Execute a compiled graph exclusively through registered operator runtimes."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Literal

import nbformat
from pydantic import BaseModel, ConfigDict, Field

from app.artifacts.evidence_profile import uploaded_file_digests
from app.artifacts.workspace_archive import runtime_versions
from app.guidance.artifacts import REGISTERED_REPORT_FORMAT, ClaimRecord, registered_output_statement
from app.guidance.contracts import ProblemSpec
from app.guidance.model_ir import (
    BlockedModelIR,
    ModelIR,
    OperatorGraphExecutionComponent,
    SolvableModelIR,
)
from app.guidance.model_ir_compiler import CompilationResult, ExecutionPlan
from app.guidance.model_validation.regression import line_coefficient_projections
from app.guidance.model_validators import (
    build_default_model_validator_registry, solution_family, validate_output_identity, validate_solution_reference,
)
from app.guidance.operators import OperatorRegistry
from app.guidance.provenance import SourceConfirmationRequired
from app.guidance.output_references import artifact_field, split_output_reference, supporting_output_ref
from app.guidance.recovery import (
    RecoveryCheckpoint, canonical_digest, file_snapshots, generated_figure_paths,
    invalidate_stage_outputs, model_source_snapshots,
)


class ExecutionContract(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class OperatorExecutionFailure(ExecutionContract):
    node_id: str
    operator_id: str
    error_type: str
    message: str
    recovery_action: str


class OperatorExecutionManifest(ExecutionContract):
    schema_version: Literal["1.0"] = "1.0"
    model_id: str
    status: Literal["passed", "partial", "failed", "blocked"]
    execution_plan_ref: str = "execution_plan.json"
    execution_plan_sha256: str
    model_sha256: str
    source_files_sha256: dict[str, str | None]
    input_files_sha256: dict[str, str | None]
    output_files_sha256: dict[str, str | None]
    output_value_sha256: dict[str, str] = Field(default_factory=dict)
    executed_node_ids: list[str]
    reused_node_ids: list[str] = Field(default_factory=list)
    generated_files: list[str]
    failure: OperatorExecutionFailure | None = None


class OperatorGraphExecutor:
    def __init__(self, *, registry: OperatorRegistry) -> None:
        self.registry = registry

    def execute(
        self,
        *,
        execution_plan: ExecutionPlan | None,
        model_ir: ModelIR,
        work_dir: Path,
    ) -> OperatorExecutionManifest:
        if execution_plan is None:
            raise ValueError("a compiled execution plan is required")
        work_dir.mkdir(parents=True, exist_ok=True)
        invalidate_stage_outputs(work_dir, "result_verification")
        values_by_subproblem: dict[str, dict[str, object]] = {}
        nodes_by_subproblem: dict[str, dict[str, str]] = {}
        projected_digests: dict[tuple[str, str], str] = {}
        executed: list[str] = []
        reused: list[str] = []
        node_fingerprints: dict[str, str] = {}
        subproblems = {item.subproblem_id: item for item in model_ir.subproblems}
        source_files = model_source_snapshots(work_dir, model_ir)
        profile = work_dir / "evidence_profile.json"
        uploads = uploaded_file_digests(json.loads(profile.read_bytes())) if profile.is_file() else None
        read_files: dict[str, str | None] = {}
        failures_by_subproblem: dict[str, OperatorExecutionFailure] = {}
        failures_by_node: dict[str, OperatorExecutionFailure] = {}
        validators = build_default_model_validator_registry()
        by_id = {node.node_id: node for node in execution_plan.graph.nodes}
        coefficient_fields = line_coefficient_projections(execution_plan.graph.nodes)

        for node in execution_plan.graph.nodes:
            values = values_by_subproblem.setdefault(node.subproblem_id, {})
            artifact_nodes = nodes_by_subproblem.setdefault(node.subproblem_id, {})
            if node.node_id in failures_by_node:
                continue
            failed_dependency = next((dep for dep in node.dependencies if dep in failures_by_node), None)
            if failed_dependency is not None:
                failures_by_node[node.node_id] = failures_by_node[failed_dependency]
                failures_by_subproblem.setdefault(node.subproblem_id, failures_by_node[node.node_id])
                # A cross-question edge makes the downstream question depend on
                # the upstream result, even if its later nodes have no local edge.
                if by_id[failed_dependency].subproblem_id != node.subproblem_id:
                    failures_by_node.update({
                        n.node_id: failures_by_node[failed_dependency] for n in by_id.values()
                        if n.subproblem_id == node.subproblem_id
                    })
                continue
            try:
                if execution_plan.operator_contract_sha256 != self.registry.contract_sha256():
                    raise ValueError("operator contract digest mismatch; recompile the Model IR")
                registered = self.registry.runtime(node.operator_id)
                if registered is None or registered.executor is None or registered.validator is None:
                    raise RuntimeError(f"operator runtime is not registered: {node.operator_id}")
                definition = registered.definition
                if definition.version != node.operator_version:
                    raise RuntimeError(f"operator version mismatch for node {node.node_id}")
                if definition.validator_id != node.validator_id:
                    raise RuntimeError(f"operator validator mismatch for node {node.node_id}")
                parameters = definition.validate_call(
                    inputs=node.inputs, parameters=node.parameters, outputs=node.outputs,
                )
                if not definition.deterministic and node.random_seed is None:
                    raise ValueError("nondeterministic operator requires an explicit random seed")
                resolved_inputs = {
                    name: _resolve_input(reference, values)
                    for name, reference in node.inputs.items()
                }
                input_files = file_snapshots(
                    work_dir, [resolved_inputs[name] for name in definition.file_inputs],
                )
                read_files.update(input_files)
                if uploads is not None:
                    for reference, digest in input_files.items():
                        if digest is None:
                            raise FileNotFoundError(f"missing uploaded file: {reference}")
                        if uploads.get(reference) != digest:
                            raise ValueError(f"file differs from registered uploaded evidence: {reference}")
                context = {
                    "input_files": input_files,
                    "operator_contract_sha256": execution_plan.operator_contract_sha256,
                    "node": node.model_dump(mode="json"),
                    "registration": definition.model_dump(mode="json"), "inputs": resolved_inputs,
                    "dependencies": {dep: node_fingerprints[dep] for dep in node.dependencies},
                    "source_files": {item.source_ref: source_files[item.source_ref]
                                     for item in subproblems[node.subproblem_id].data},
                }
                checkpoint = RecoveryCheckpoint(work_dir, "operators", node.node_id)
                raw_outputs = checkpoint.load(context)
                if raw_outputs is not None:
                    try:
                        registered.validate_outputs(raw_outputs)
                    except ValueError:
                        raw_outputs = None
                was_reused = raw_outputs is not None
                if raw_outputs is None:
                    checkpoint.discard()
                    raw_outputs = registered.invoke(
                        inputs=resolved_inputs,
                        parameters=parameters,
                        random_seed=node.random_seed,
                        work_dir=work_dir,
                    )
                registered.validate_outputs(raw_outputs)
                for output in raw_outputs.values():
                    validate_output_identity(node, output)
                output_ports = list(definition.outputs)
                if node.node_id in coefficient_fields:
                    alias, path = coefficient_fields[node.node_id]
                    if canonical_digest(raw_outputs["value"]) != canonical_digest(artifact_field(values[alias], path)):
                        raise ValueError(f"extracted coefficient differs from {alias}.{path}")
                if solution_family(node):
                    validators.assess_solution(
                        root=work_dir, model=model_ir, nodes=execution_plan.graph.nodes, node=node,
                        value=raw_outputs[output_ports[0]], inputs=resolved_inputs,
                    )
                checkpoint.save(context, raw_outputs, files=generated_figure_paths(raw_outputs))
                node_fingerprints[node.node_id] = canonical_digest({"context": context, "outputs": raw_outputs})
                if was_reused:
                    reused.append(node.node_id)
                for artifact, port_name in zip(node.outputs, output_ports):
                    values[artifact] = raw_outputs[port_name]
                    artifact_nodes[artifact] = node.node_id
                    if solution_family(node) == "regression" or any(
                        a.value_ref.startswith(artifact + ".") for a in subproblems[node.subproblem_id].final_answers
                    ):
                        projected_digests[node.subproblem_id, artifact] = canonical_digest(raw_outputs[port_name])
                executed.append(node.node_id)
            except Exception as error:
                failure = OperatorExecutionFailure(
                    node_id=node.node_id,
                    operator_id=node.operator_id,
                    error_type=type(error).__name__,
                    message=str(error) or type(error).__name__,
                    recovery_action=_failure_recovery_action(error, node.node_id),
                )
                failures_by_subproblem.setdefault(node.subproblem_id, failure)
                failures_by_node[node.node_id] = failure
                owner = subproblems[node.subproblem_id]
                if isinstance(error, FileNotFoundError) and all(source_files[d.source_ref] is None for d in owner.data):
                    # No answer in this subproblem can cite a surviving primary source.
                    failures_by_node.update(dict.fromkeys(owner.execution_node_ids, failure))

        failures_by_answer = {}
        for part in model_ir.subproblems:
            if not isinstance(part, SolvableModelIR):
                continue
            sid = part.subproblem_id
            for answer in part.final_answers:
                producer = None
                try:
                    alias, path = split_output_reference(answer.value_ref, part.output_producers)
                    producer = part.output_producers[alias]
                    if producer in failures_by_node:
                        continue
                    validate_solution_reference(producer, answer.evidence_ids, by_id)
                    if path:
                        projected = artifact_field(values_by_subproblem[sid][alias], path)
                        validate_output_identity(by_id[producer], projected, projected=True)
                except (ValueError, KeyError) as error:
                    failure = OperatorExecutionFailure(
                        node_id=producer or answer.id,
                        operator_id=by_id[producer].operator_id if producer in by_id else "answer",
                        error_type="InvalidAnswer", message=str(error),
                        recovery_action="Correct the approved output field and its references, then rerun.",
                    )
                    failures_by_answer[sid, answer.id] = failure
                    failures_by_subproblem.setdefault(sid, failure)
        _propagate_subproblem_failures(work_dir, model_ir, failures_by_subproblem, failures_by_node)
        first_failure = next(iter(failures_by_subproblem.values()), None)
        parameter_registry = _parameter_registry(
            model_ir,
            values_by_subproblem,
            nodes_by_subproblem,
            failed_subproblem_ids=set(failures_by_subproblem),
        )
        result_registry = _result_registry(
            model_ir,
            values_by_subproblem,
            nodes_by_subproblem,
            failures_by_subproblem=failures_by_subproblem,
            failures_by_node=failures_by_node,
            failures_by_answer=failures_by_answer, coefficient_fields=coefficient_fields,
        )
        has_verified = bool(result_registry["verified_results"])
        output_value_sha256 = {}
        for row in result_registry["verified_results"]:
            if "support_ref" in row:
                sid = row["subproblem_id"]
                output, _ = split_output_reference(row["value_ref"], nodes_by_subproblem[sid])
                output_value_sha256[row["support_ref"]] = projected_digests[sid, output]
        figures = [
            value
            for sid, outputs in values_by_subproblem.items() if sid not in failures_by_subproblem
            for value in outputs.values() if isinstance(value, dict)
            and {"path", "role", "linked_result_ids"} <= set(value)
        ]
        figure_registry = {
            "figures": figures,
            "summary": {"total_count": len(figures)},
        }
        _write_json(work_dir / "parameter_registry.json", parameter_registry)
        _write_json(work_dir / "result_registry.json", result_registry)
        _write_json(work_dir / "figure_registry.json", figure_registry)
        if first_failure is not None and not has_verified:
            _write_failed_notebook(work_dir / "notebook.ipynb", execution_plan, first_failure)
        else:
            _write_notebook(work_dir / "notebook.ipynb", execution_plan)

        plan_payload = execution_plan.model_dump_json()
        _write_json(work_dir / "workspace_runtime.json", runtime_versions())
        generated_files = [
            "execution_plan.json",
            "workspace_runtime.json",
            "notebook.ipynb",
            "parameter_registry.json",
            "result_registry.json",
            "figure_registry.json",
            "execution_manifest.json",
        ]
        status: Literal["passed", "partial", "failed"] = (
            "passed"
            if first_failure is None
            else ("partial" if has_verified else "failed")
        )
        manifest = OperatorExecutionManifest(
            model_id=model_ir.model_id,
            status=status,
            execution_plan_sha256=hashlib.sha256(plan_payload.encode("utf-8")).hexdigest(),
            model_sha256=canonical_digest(model_ir),
            source_files_sha256=source_files,
            input_files_sha256=read_files,
            output_files_sha256=file_snapshots(work_dir, [
                name for name in generated_files if name not in {"execution_manifest.json", "execution_plan.json"}
            ] + [figure["path"] for figure in figures]),
            output_value_sha256=output_value_sha256,
            executed_node_ids=list(executed),
            reused_node_ids=reused,
            generated_files=generated_files,
            failure=first_failure,
        )
        _write_json(work_dir / "execution_manifest.json", manifest.model_dump(mode="json"))
        return manifest

    def write_blocked(
        self,
        *,
        compilation_result: CompilationResult,
        model_ir: ModelIR,
        work_dir: Path,
    ) -> OperatorExecutionManifest:
        work_dir.mkdir(parents=True, exist_ok=True)
        _write_json(
            work_dir / "parameter_registry.json",
            {"parameters": [], "summary": {"total_count": 0, "blocked_count": 0}},
        )
        _write_json(
            work_dir / "result_registry.json",
            {
                "verified_results": [],
                "blocked_results": [
                    {
                        "id": f"compilation_block_{index}",
                        "reason": diagnostic.message,
                        "code": diagnostic.code,
                        "subproblem_id": diagnostic.subproblem_id,
                        "node_id": diagnostic.node_id,
                        "recovery_action": _compilation_recovery_action(diagnostic.code),
                    }
                    for index, diagnostic in enumerate(
                        compilation_result.diagnostics,
                        start=1,
                    )
                ],
                "summary": {
                    "coverage_status": "blocked",
                    "verified_count": 0,
                    "blocked_count": len(compilation_result.diagnostics),
                },
            },
        )
        _write_json(
            work_dir / "figure_registry.json",
            {"figures": [], "summary": {"total_count": 0}},
        )
        _write_blocked_notebook(work_dir / "notebook.ipynb", model_ir.model_id)
        generated_files = [
            "compilation_result.json",
            "notebook.ipynb",
            "parameter_registry.json",
            "result_registry.json",
            "figure_registry.json",
            "execution_manifest.json",
        ]
        manifest = OperatorExecutionManifest(
            model_id=model_ir.model_id,
            status="blocked",
            execution_plan_sha256="",
            model_sha256=canonical_digest(model_ir),
            source_files_sha256=model_source_snapshots(work_dir, model_ir),
            input_files_sha256={},
            output_files_sha256=file_snapshots(work_dir, [name for name in generated_files if name != "execution_manifest.json"]),
            executed_node_ids=[],
            generated_files=generated_files,
        )
        _write_json(work_dir / "execution_manifest.json", manifest.model_dump(mode="json"))
        return manifest


def _resolve_input(reference: str, values: dict[str, object]) -> object:
    owner, separator, field = reference.partition(".")
    if separator and owner in values:
        value = values[owner]
        if isinstance(value, dict) and field in value:
            return value[field]
    if reference in values:
        return values[reference]
    return reference


def _parameter_registry(
    model_ir: ModelIR,
    values_by_subproblem: dict[str, dict[str, object]],
    nodes_by_subproblem: dict[str, dict[str, str]],
    *,
    failed_subproblem_ids: set[str] | None = None,
) -> dict:
    blocked_subproblems = failed_subproblem_ids or set()
    parameters: list[dict] = []
    for subproblem in model_ir.subproblems:
        if (
            not isinstance(subproblem, SolvableModelIR)
            or subproblem.subproblem_id in blocked_subproblems
        ):
            continue
        values = values_by_subproblem.get(subproblem.subproblem_id, {})
        artifact_nodes = nodes_by_subproblem.get(subproblem.subproblem_id, {})
        for component in subproblem.execution_components:
            if not isinstance(component, OperatorGraphExecutionComponent):
                continue
            for variable in component.variables:
                if variable.role != "unknown_parameter" or variable.id not in values:
                    continue
                parameters.append({
                    "parameter_id": variable.id,
                    "symbol": variable.symbol,
                    "value": values[variable.id],
                    "unit": variable.unit,
                    "source_node": artifact_nodes[variable.id],
                    "status": "estimated",
                })
    return {
        "parameters": parameters,
        "summary": {"total_count": len(parameters), "blocked_count": 0},
    }


def _propagate_subproblem_failures(root, model_ir, failures, node_failures):
    """ProblemSpec dependencies may point to a later subproblem in the execution plan."""
    path = root / "problem_spec.json"
    if not failures or not path.is_file():
        return
    spec = ProblemSpec.model_validate_json(path.read_bytes())
    components = {s.subproblem_id: s for s in model_ir.subproblems if isinstance(s, SolvableModelIR)}
    pending = {s.id: s.depends_on_subproblem_ids for s in spec.subproblems if s.id in components}
    while True:
        blocked = {sid: next(failures[d] for d in deps if d in failures)
                   for sid, deps in pending.items() if any(d in failures for d in deps)}
        if not blocked:
            return
        for sid, upstream in blocked.items():
            pending.pop(sid)
            failures[sid] = upstream
            node_failures.update(dict.fromkeys(components[sid].execution_node_ids, upstream))


def _result_registry(
    model_ir: ModelIR,
    values_by_subproblem: dict[str, dict[str, object]],
    nodes_by_subproblem: dict[str, dict[str, str]],
    *,
    failures_by_subproblem: dict[str, OperatorExecutionFailure] | None = None,
    failures_by_node: dict[str, OperatorExecutionFailure] | None = None,
    failures_by_answer: dict[tuple[str, str], OperatorExecutionFailure] | None = None,
    coefficient_fields: dict[str, tuple[str, str]] | None = None,
) -> dict:
    runtime_failures = failures_by_subproblem or {}
    node_failures = failures_by_node or {}
    verified: list[dict] = []
    blocked: list[dict] = []
    claims: list[dict] = []
    supporting_outputs: dict[str, dict[str, dict]] = {}
    for subproblem in model_ir.subproblems:
        if isinstance(subproblem, BlockedModelIR):
            blocked.append({
                "id": "blocked_" + subproblem.subproblem_id.replace(".", "_"),
                "subproblem_id": subproblem.subproblem_id,
                "reason": subproblem.blocking_reason,
                "missing_inputs": subproblem.missing_inputs,
                "recovery_action": subproblem.recovery_action,
                "expected_outputs": subproblem.expected_outputs,
            })
            continue
        if not isinstance(subproblem, SolvableModelIR):
            continue
        assumption_statements = [
            assumption.statement for assumption in subproblem.assumptions
        ]
        sid = subproblem.subproblem_id
        values = values_by_subproblem.get(sid, {})
        artifact_nodes = nodes_by_subproblem.get(sid, {})
        variables = {item.id: item for component in subproblem.execution_components
                     if isinstance(component, OperatorGraphExecutionComponent) for item in component.variables}
        producers = subproblem.output_producers
        answer_failures = {identifier: failure for (owner, identifier), failure in (failures_by_answer or {}).items()
                           if owner == sid}
        for answer in subproblem.final_answers:
            try:
                alias, _ = split_output_reference(answer.value_ref, producers)
            except ValueError:
                continue
            for node_id in [producers[alias], *answer.evidence_ids]:
                if node_id in node_failures:
                    answer_failures[answer.id] = node_failures[node_id]
                    break
        whole_answers = {answer.value_ref: answer.id for answer in subproblem.final_answers
                         if answer.value_ref in values and answer.id not in answer_failures}
        for answer in subproblem.final_answers:
            if failure := answer_failures.get(answer.id):
                blocked.append({
                    "id": answer.id,
                    "subproblem_id": sid,
                    "reason": f"{failure.error_type}: {failure.message}",
                    "failed_node_id": failure.node_id,
                    "failed_operator_id": failure.operator_id,
                    "recovery_action": failure.recovery_action,
                })
                continue
            try:
                output, path = split_output_reference(answer.value_ref, values)
                source_node = artifact_nodes[output]
                value = artifact_field(values[output], path) if path else values[output]
            except (ValueError, KeyError) as exc:
                blocked.append({
                    "id": answer.id,
                    "subproblem_id": subproblem.subproblem_id,
                    "reason": f"missing runtime value: {answer.value_ref} ({exc})",
                })
                continue
            variable = variables.get(answer.value_ref)
            projection = {}
            # Keep the extractor as the producing node. Its field evidence belongs to the fit.
            if source_node in (coefficient_fields or {}):
                output, path = coefficient_fields[source_node]
            if path:
                if output in whole_answers:
                    reference = f"result_registry.json#{whole_answers[output]}"
                else:
                    reference = supporting_output_ref(sid, output)
                    supporting_outputs.setdefault(sid, {})[output] = {"source_node": artifact_nodes[output], "value": values[output]}
                projection = {"value_ref": f"{output}.{path}", "support_ref": reference}
            verified.append({
                "id": answer.id,
                "subproblem_id": subproblem.subproblem_id,
                "value": value,
                "unit": variable.unit if variable is not None else "unspecified",
                "source_node": source_node,
                "evidence_ids": answer.evidence_ids,
                "status": answer.status,
                **projection,
            })
            claims.append(ClaimRecord(
                id=answer.id,
                status=answer.status,
                claim_text=registered_output_statement(answer.id, source_node),
                evidence_ids=[answer.id],
                assumptions=assumption_statements,
                risk=(
                    "Conditional result: valid only under the registered modeling "
                    "assumptions and their alternative-scenario checks."
                    if assumption_statements
                    else "No additional modeling assumptions are registered."
                ),
            ).model_dump(mode="json"))
    covered_subproblems = {
        str(item.get("subproblem_id") or "")
        for item in blocked
        if item.get("subproblem_id")
    }
    for subproblem_id, failure in runtime_failures.items():
        if subproblem_id in covered_subproblems:
            continue
        blocked.append({
            "id": f"execution_failure_{failure.node_id}",
            "subproblem_id": subproblem_id,
            "reason": f"{failure.error_type}: {failure.message}",
            "failed_node_id": failure.node_id,
            "failed_operator_id": failure.operator_id,
            "recovery_action": failure.recovery_action,
        })
    return {
        "verified_results": verified,
        **({"supporting_outputs": supporting_outputs} if supporting_outputs else {}),
        "blocked_results": blocked,
        "summary": {
            "report_format": REGISTERED_REPORT_FORMAT,
            "coverage_status": "complete" if not blocked else ("partial" if verified else "blocked"),
            "verified_count": len(verified),
            "blocked_count": len(blocked),
            **({"claim_registry": claims} if (claims or not runtime_failures) else {}),
        },
    }


def _failure_recovery_action(error: Exception, node_id: str) -> str:
    if isinstance(error, SourceConfirmationRequired):
        return ("请在“修改题面或补充数据”中填入确认后的完整题面，写明变量、单位、目标及所有限制，"
                "再点击“补充数据并重新建模”。旧任务保留。")
    if isinstance(error, FileNotFoundError):
        return (
            "Provide the declared attachment at the registered workspace path, "
            f"then rerun node {node_id}."
        )
    if isinstance(error, ValueError):
        return (
            f"Correct the declared inputs, dimensions, bounds, or model assumptions for node {node_id}, "
            "then recompile and rerun the execution plan."
        )
    return (
        f"Inspect the registered inputs and operator diagnostics for node {node_id}, "
        "correct the failure, and rerun the same execution plan."
    )


def _compilation_recovery_action(code: str) -> str:
    if code in {"input_type_mismatch", "output_type_mismatch", "unit_conflict"}:
        return (
            "Align the declared variable and operator units and value kinds in Model IR, "
            "then compile the execution plan again."
        )
    if code == "operator_not_registered":
        return (
            "Register a problem-independent operator with the required typed ports, "
            "or mark the affected subproblem blocked with the missing capability."
        )
    if code == "precondition_unsatisfied":
        return (
            "Satisfy and record the operator mathematical preconditions in Model IR, "
            "then compile again."
        )
    return "Correct the reported Model IR contract diagnostic, then compile again."


def _write_json(path: Path, payload: dict) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    temporary.replace(path)


def _write_notebook(path: Path, execution_plan: ExecutionPlan) -> None:
    notebook = nbformat.v4.new_notebook(
        metadata={"execution_plan": "execution_plan.json"},
        cells=[
            nbformat.v4.new_markdown_cell(
                "# Reproducible operator execution\n\n"
                "This notebook records the validated execution plan; registered operators remain "
                "the runtime source of truth."
            ),
            nbformat.v4.new_code_cell(
                "import json\n"
                "with open('execution_plan.json', encoding='utf-8') as stream:\n"
                "    execution_plan = json.load(stream)\n"
                "execution_plan"
            ),
        ],
    )
    notebook.metadata["model_id"] = execution_plan.model_id
    nbformat.write(notebook, path)


def _write_blocked_notebook(path: Path, model_id: str) -> None:
    notebook = nbformat.v4.new_notebook(
        metadata={"model_id": model_id, "execution_status": "blocked"},
        cells=[
            nbformat.v4.new_markdown_cell(
                "# Operator execution blocked\n\n"
                "See `compilation_result.json` for missing operators or invalid contracts."
            )
        ],
    )
    nbformat.write(notebook, path)


def _write_failed_notebook(
    path: Path,
    execution_plan: ExecutionPlan,
    failure: OperatorExecutionFailure,
) -> None:
    notebook = nbformat.v4.new_notebook(
        metadata={
            "model_id": execution_plan.model_id,
            "execution_plan": "execution_plan.json",
            "execution_status": "failed",
            "failed_node_id": failure.node_id,
        },
        cells=[
            nbformat.v4.new_markdown_cell(
                "# Operator execution failed\n\n"
                f"- Node: `{failure.node_id}`\n"
                f"- Operator: `{failure.operator_id}`\n"
                f"- Error: `{failure.error_type}`\n"
                f"- Message: {failure.message}\n"
                f"- Recovery: {failure.recovery_action}\n\n"
                "No missing downstream result is verified. See `result_registry.json` for blocked outputs."
            )
        ],
    )
    nbformat.write(notebook, path)
