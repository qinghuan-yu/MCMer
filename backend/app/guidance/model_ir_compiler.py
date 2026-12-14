"""Compile validated Model IR into a typed, topological operator graph."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import PurePosixPath
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.artifacts.evidence_profile import uploaded_file_digests
from app.guidance.contracts import ProblemSpec
from app.guidance.indexed_linear import (
    expand_indexed_linear_model,
    validate_indexed_linear_model_structure,
)
from app.guidance.model_ir import (
    BlockedModelIR,
    IndexedLinearExecutionComponent,
    ModelIR,
    OperatorGraphExecutionComponent,
    OperatorInvocation,
    SolvableModelIR,
    declared_artifact_ids,
)
from app.guidance.operators import OperatorDefinition, OperatorPort, OperatorRegistry


class CompilerContract(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class CompilationDiagnostic(CompilerContract):
    code: str
    subproblem_id: str
    node_id: str | None = None
    message: str


class BlockedCompilation(CompilerContract):
    subproblem_id: str
    missing_operator_ids: list[str] = Field(default_factory=list)
    recovery_action: str


class ExecutionNode(CompilerContract):
    node_id: str
    subproblem_id: str
    ir_source: str
    operator_id: str
    operator_version: str
    inputs: dict[str, str]
    outputs: list[str]
    parameters: dict
    random_seed: int | None = None
    validator_id: str
    dependencies: list[str] = Field(default_factory=list)


class OperatorExecutionGraph(CompilerContract):
    nodes: list[ExecutionNode]


class ExecutionPlan(CompilerContract):
    schema_version: Literal["1.0"] = "1.0"
    model_id: str
    operator_contract_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    graph: OperatorExecutionGraph


class CompilationResult(CompilerContract):
    status: Literal["compiled", "blocked"]
    execution_plan: ExecutionPlan | None = None
    blocked_subproblems: list[BlockedCompilation] = Field(default_factory=list)
    diagnostics: list[CompilationDiagnostic] = Field(default_factory=list)


class ModelIRCompiler:
    def __init__(self, *, registry: OperatorRegistry) -> None:
        self.registry = registry

    def compile(
        self,
        model_ir: ModelIR,
        *,
        model_ir_ref: str = "model_ir.json",
        problem_spec: ProblemSpec | Mapping[str, Any] | None = None,
        evidence_profile: Mapping[str, Any] | Any | None = None,
    ) -> CompilationResult:
        diagnostics: list[CompilationDiagnostic] = []
        blocked: list[BlockedCompilation] = []
        nodes: list[ExecutionNode] = []
        locked_facts: Sequence[Any] | None = None
        if isinstance(problem_spec, ProblemSpec):
            locked_facts = problem_spec.locked_facts
        elif isinstance(problem_spec, Mapping):
            raw_facts = problem_spec.get("locked_facts")
            if isinstance(raw_facts, Sequence):
                locked_facts = raw_facts

        node_counts = Counter(node for sub in model_ir.subproblems if isinstance(sub, SolvableModelIR)
                              for node in sub.execution_node_ids)
        for subproblem in model_ir.subproblems:
            if isinstance(subproblem, BlockedModelIR):
                blocked.append(BlockedCompilation(
                    subproblem_id=subproblem.subproblem_id,
                    recovery_action=subproblem.recovery_action,
                ))
                continue
            sub_diagnostics, sub_nodes, missing = self._compile_subproblem(
                subproblem,
                model_ir_ref=model_ir_ref,
                locked_facts=locked_facts,
                evidence_profile=evidence_profile,
            )
            for node_id in subproblem.execution_node_ids:
                if node_counts[node_id] > 1:
                    sub_diagnostics.append(CompilationDiagnostic(
                        code="ambiguous_node", subproblem_id=subproblem.subproblem_id, node_id=node_id,
                        message=f"execution node ID is not unique in the execution manifest: {node_id}",
                    ))
            diagnostics.extend(sub_diagnostics)
            nodes.extend(sub_nodes)
            if sub_diagnostics:
                blocked.append(BlockedCompilation(
                    subproblem_id=subproblem.subproblem_id,
                    missing_operator_ids=missing,
                    recovery_action=(
                        "Register and verify the missing operators, then recompile the approved "
                        "Model IR."
                        if missing
                        else "Resolve the compiler diagnostics, then recompile the approved Model IR."
                    ),
                ))

        if diagnostics:
            return CompilationResult(
                status="blocked",
                blocked_subproblems=blocked,
                diagnostics=diagnostics,
            )
        return CompilationResult(
            status="compiled",
            blocked_subproblems=blocked,
            execution_plan=ExecutionPlan(
                model_id=model_ir.model_id,
                operator_contract_sha256=self.registry.contract_sha256(),
                graph=OperatorExecutionGraph(nodes=nodes),
            ),
        )

    def compile_to_file(
        self,
        model_ir: ModelIR,
        *,
        output_path,
        model_ir_ref: str = "model_ir.json",
        problem_spec: ProblemSpec | Mapping[str, Any] | None = None,
        evidence_profile: Mapping[str, Any] | Any | None = None,
    ) -> CompilationResult:
        result = self.compile(
            model_ir,
            model_ir_ref=model_ir_ref,
            problem_spec=problem_spec,
            evidence_profile=evidence_profile,
        )
        if result.execution_plan is None:
            return result
        output_path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = output_path.with_name(output_path.name + ".tmp")
        temporary_path.write_text(
            result.execution_plan.model_dump_json(indent=2),
            encoding="utf-8",
        )
        temporary_path.replace(output_path)
        return result

    def _compile_subproblem(
        self,
        subproblem: SolvableModelIR,
        *,
        model_ir_ref: str,
        locked_facts: Sequence[Any] | None = None,
        evidence_profile: Mapping[str, Any] | Any | None = None,
    ) -> tuple[list[CompilationDiagnostic], list[ExecutionNode], list[str]]:
        diagnostics: list[CompilationDiagnostic] = []
        variables, invocation_list, indexed_component, ir_sources = _execution_parts(
            subproblem,
            model_ir_ref=model_ir_ref,
        )
        definitions: dict[str, OperatorDefinition] = {}
        missing = sorted({
            invocation.operator_id
            for invocation in invocation_list
            if self.registry.get(invocation.operator_id) is None
        })
        for operator_id in missing:
            diagnostics.append(CompilationDiagnostic(
                code="missing_operator",
                subproblem_id=subproblem.subproblem_id,
                message=f"operator is not registered: {operator_id}",
            ))
        for invocation in invocation_list:
            definition = self.registry.get(invocation.operator_id)
            if definition is not None:
                definitions[invocation.node_id] = definition

        # Resolve local output names once, before both type checking and dependency sorting.
        output_ports: dict[str, OperatorPort] = {}
        qualified_aliases: dict[str, str] = {}
        for invocation in invocation_list:
            definition = definitions.get(invocation.node_id)
            if definition is None:
                continue
            for alias, (name, port) in zip(invocation.outputs, definition.outputs.items()):
                if alias in output_ports:
                    diagnostics.append(CompilationDiagnostic(
                        code="ambiguous_artifact", subproblem_id=subproblem.subproblem_id, node_id=invocation.node_id,
                        message=f"multiple operator outputs produce the alias {alias!r}",
                    ))
                output_ports[alias] = port
                for field in {name, alias}:
                    key = f"{invocation.node_id}.{field}"
                    if key in qualified_aliases and qualified_aliases[key] != alias:
                        diagnostics.append(CompilationDiagnostic(
                            code="ambiguous_artifact", subproblem_id=subproblem.subproblem_id, node_id=invocation.node_id,
                            message=f"qualified reference {key!r} names different outputs",
                        ))
                    qualified_aliases[key] = alias
        invocation_list = [node.model_copy(update={"inputs": {
            port: qualified_aliases.get(ref, ref) for port, ref in node.inputs.items()
        }}) for node in invocation_list]

        diagnostics.extend(self._data_reference_diagnostics(subproblem))
        compiled_indexed_model: dict | None = None
        indexed_model_template: dict | None = None
        indexed_node_id: str | None = None
        runtime_parameter_inputs: dict[str, str] = {}
        extra_dependencies: dict[str, set[str]] = {}
        graph_milp_invocations = [
            invocation
            for invocation in invocation_list
            if invocation.operator_id == "optimization.milp"
            and (
                indexed_component is None
                or invocation.node_id != indexed_component.solver_node_id
            )
        ]
        if indexed_component is not None:
            indexed_model = indexed_component.model
            indexed_node_id = indexed_component.solver_node_id
            runtime_parameters = [
                parameter
                for parameter in indexed_model.parameters
                if parameter.runtime_source is not None
            ]
            if runtime_parameters:
                indexed_model_template = indexed_model.model_dump(mode="json")
                diagnostics.extend(
                    CompilationDiagnostic(
                        code=issue.code,
                        subproblem_id=subproblem.subproblem_id,
                        node_id=indexed_node_id,
                        message=issue.message,
                    )
                    for issue in validate_indexed_linear_model_structure(
                        indexed_model,
                        locked_facts=locked_facts,
                        evidence_profile=evidence_profile,
                    )
                )
                artifact_producers = _artifact_producers(invocation_list)
                runtime_parameter_inputs = {
                    parameter.id: parameter.runtime_source.artifact_ref
                    for parameter in runtime_parameters
                    if parameter.runtime_source is not None
                }
                for parameter_id, artifact in runtime_parameter_inputs.items():
                    if artifact not in artifact_producers:
                        diagnostics.append(CompilationDiagnostic(
                            code="indexed_runtime_source_unknown_artifact",
                            subproblem_id=subproblem.subproblem_id,
                            node_id=indexed_node_id,
                            message=(
                                f"runtime parameter {parameter_id!r} references "
                                f"an unknown operator artifact: {artifact}"
                            ),
                        ))
                extra_dependencies[indexed_node_id] = {
                    artifact_producers[artifact]
                    for artifact in runtime_parameter_inputs.values()
                    if artifact in artifact_producers
                }
            else:
                compiled_indexed_model, indexed_issues = expand_indexed_linear_model(
                    indexed_model,
                    locked_facts=locked_facts,
                    evidence_profile=evidence_profile,
                )
                diagnostics.extend(
                    CompilationDiagnostic(
                        code=issue.code,
                        subproblem_id=subproblem.subproblem_id,
                        node_id=indexed_node_id,
                        message=issue.message,
                    )
                    for issue in indexed_issues
                )
        elif graph_milp_invocations:
            diagnostics.append(CompilationDiagnostic(
                code="indexed_model_required",
                subproblem_id=subproblem.subproblem_id,
                node_id=graph_milp_invocations[0].node_id,
                message=(
                    "optimization.milp must be owned by an indexed_linear "
                    "execution component"
                ),
            ))
        order, cycle = _topological_order(
            invocation_list,
            extra_dependencies=extra_dependencies,
        )
        if cycle:
            diagnostics.append(CompilationDiagnostic(
                code="operator_cycle",
                subproblem_id=subproblem.subproblem_id,
                message="operator dependency cycle: " + " -> ".join(cycle),
            ))

        variables = {item.id: item for item in variables}
        data = {item.id: item for item in subproblem.data}
        invocations = {item.node_id: item for item in invocation_list}
        declared_artifacts = declared_artifact_ids(
            variables=list(variables.values()),
            final_answers=subproblem.final_answers,
            operator_outputs=[name for invocation in invocation_list for name in invocation.outputs],
            indexed_parameters=indexed_component.model.parameters if indexed_component is not None else (),
        )
        satisfied_preconditions = {
            *subproblem.validation.identifiability_checks,
            *subproblem.validation.evidence_checks,
            *subproblem.validation.robustness_checks,
        }

        files = file_input_paths(evidence_profile, subproblem.data)
        for invocation in invocation_list:
            definition = definitions.get(invocation.node_id)
            if definition is None:
                continue
            for message in file_input_errors(invocation.node_id, definition, invocation.inputs, files).values():
                diagnostics.append(CompilationDiagnostic(
                    code="unregistered_file_input", subproblem_id=subproblem.subproblem_id,
                    node_id=invocation.node_id, message=message,
                ))
            expected_inputs = set(definition.inputs)
            actual_inputs = set(invocation.inputs)
            if expected_inputs != actual_inputs:
                diagnostics.append(CompilationDiagnostic(
                    code="input_schema_mismatch",
                    subproblem_id=subproblem.subproblem_id,
                    node_id=invocation.node_id,
                    message=(
                        f"expected input ports {sorted(expected_inputs)}, got "
                        f"{sorted(actual_inputs)}"
                    ),
                ))
            for port_name in sorted(expected_inputs & actual_inputs):
                actual = _reference_port(
                    invocation.inputs[port_name],
                    variables=variables,
                    data=data,
                    output_ports=output_ports,
                )
                expected = definition.inputs[port_name]
                reference = invocation.inputs[port_name]
                owner, separator, field = reference.partition(".")
                if actual is None:
                    owner_port = output_ports.get(owner)
                    dynamic_field = separator and owner_port and owner_port.value_kind in {"artifact", "table"}
                    source_field = separator and owner in data and field in data[owner].fields
                    file_reference = port_name in definition.file_inputs and owner not in invocations and owner not in output_ports
                    if dynamic_field or source_field or file_reference:
                        continue
                    code = "unknown_operator_output" if owner in invocations else "unknown_input_reference"
                    diagnostics.append(CompilationDiagnostic(
                        code=code, subproblem_id=subproblem.subproblem_id, node_id=invocation.node_id,
                        message=f"input {port_name!r} refers to an undeclared value or field: {reference!r}",
                    ))
                elif not _ports_match(actual, expected):
                    diagnostics.append(CompilationDiagnostic(
                        code="input_type_mismatch",
                        subproblem_id=subproblem.subproblem_id,
                        node_id=invocation.node_id,
                        message=(
                            f"input {port_name!r} expects {expected.value_kind}/{expected.unit}, "
                            f"got {actual.value_kind}/{actual.unit}"
                        ),
                    ))
            expected_outputs = list(definition.outputs.values())
            if len(expected_outputs) != len(invocation.outputs):
                diagnostics.append(CompilationDiagnostic(
                    code="output_schema_mismatch",
                    subproblem_id=subproblem.subproblem_id,
                    node_id=invocation.node_id,
                    message=(
                        f"expected {len(expected_outputs)} outputs, got "
                        f"{len(invocation.outputs)}"
                    ),
                ))
            for artifact, expected in zip(invocation.outputs, expected_outputs):
                if artifact not in declared_artifacts:
                    diagnostics.append(CompilationDiagnostic(
                        code="undeclared_artifact",
                        subproblem_id=subproblem.subproblem_id,
                        node_id=invocation.node_id,
                        message=f"operator output is not declared by Model IR: {artifact}",
                    ))
                mismatch = output_variable_mismatch(variables.get(artifact), expected)
                if mismatch:
                    diagnostics.append(CompilationDiagnostic(
                        code="output_type_mismatch", subproblem_id=subproblem.subproblem_id,
                        node_id=invocation.node_id, message=mismatch,
                    ))
            for precondition in definition.preconditions:
                if precondition not in satisfied_preconditions:
                    diagnostics.append(CompilationDiagnostic(
                        code="precondition_unsatisfied",
                        subproblem_id=subproblem.subproblem_id,
                        node_id=invocation.node_id,
                        message=f"operator precondition is not satisfied: {precondition}",
                    ))
            if not definition.deterministic and invocation.random_seed is None:
                diagnostics.append(CompilationDiagnostic(
                    code="random_seed_required",
                    subproblem_id=subproblem.subproblem_id,
                    node_id=invocation.node_id,
                    message="nondeterministic operator requires an explicit random seed",
                ))

        compiled_nodes: list[ExecutionNode] = []
        if order is not None:
            for node_id in order:
                invocation = invocations[node_id]
                definition = definitions.get(node_id)
                if definition is None:
                    continue
                if node_id == indexed_node_id and compiled_indexed_model is None and indexed_model_template is None:
                    # 展开失败已有精确数学诊断，不对未生成的系统参数再报必填错误。
                    continue
                inputs = (
                    {**invocation.inputs, **runtime_parameter_inputs}
                    if node_id == indexed_node_id else invocation.inputs
                )
                parameters = (
                    {"compiled_model": compiled_indexed_model}
                    if node_id == indexed_node_id and compiled_indexed_model is not None
                    else {"indexed_model_template": indexed_model_template}
                    if node_id == indexed_node_id and indexed_model_template is not None
                    else invocation.parameters
                )
                try:
                    parameters = definition.validate_call(
                        inputs=inputs, parameters=parameters, outputs=invocation.outputs,
                    )
                except ValueError as exc:
                    diagnostics.append(CompilationDiagnostic(
                        code="operator_call_contract_invalid",
                        subproblem_id=subproblem.subproblem_id,
                        node_id=node_id, message=str(exc),
                    ))
                    continue
                compiled_nodes.append(ExecutionNode(
                    node_id=node_id,
                    subproblem_id=subproblem.subproblem_id,
                    ir_source=ir_sources[node_id],
                    operator_id=definition.operator_id,
                    operator_version=definition.version,
                    inputs=inputs,
                    outputs=invocation.outputs,
                    parameters=parameters,
                    random_seed=invocation.random_seed,
                    validator_id=definition.validator_id,
                    dependencies=sorted(_node_dependencies(
                        invocation,
                        node_ids=set(invocations),
                        artifact_producers=_artifact_producers(invocation_list),
                    ) | extra_dependencies.get(node_id, set())),
                ))
        return diagnostics, compiled_nodes, missing

    @staticmethod
    def _data_reference_diagnostics(
        subproblem: SolvableModelIR,
    ) -> list[CompilationDiagnostic]:
        diagnostics: list[CompilationDiagnostic] = []
        for data_ref in subproblem.data:
            path = data_ref.source_ref.split("#", 1)[0].replace("\\", "/")
            parsed = PurePosixPath(path)
            if parsed.is_absolute() or ".." in parsed.parts or re.match(r"^[A-Za-z]:", path):
                diagnostics.append(CompilationDiagnostic(
                    code="unsafe_data_reference",
                    subproblem_id=subproblem.subproblem_id,
                    message=f"data reference escapes the workspace: {data_ref.source_ref}",
                ))
        return diagnostics


def file_input_paths(profile, data) -> list[str] | None:
    """Validate references here. Missing uploads fail on their own execution node."""
    if profile is None:
        return None
    declared = {d.source_ref.partition("#")[0] for d in data}
    uploaded = uploaded_file_digests(profile)
    return sorted(path for path in declared if path in uploaded or path.startswith("data/"))


def file_input_errors(node_id, definition, inputs, files) -> dict[str, str]:
    if files is None:
        return {}
    problems = {}
    for port in definition.file_inputs:
        if port in inputs and inputs[port] not in files:
            field = f"{node_id}.{port}"
            problems[field] = f"{field} requires a file source_ref, declared paths: {files[:10]}"
    return problems


def output_variable_mismatch(variable, expected: OperatorPort) -> str | None:
    """Use the same check in the editable draft and the final compiler."""
    if variable is None:
        return None
    actual = OperatorPort(
        value_kind=expected.value_kind if expected.value_kind in {"table", "artifact"} else _value_kind(variable.shape),
        unit=variable.unit,
    )
    if not _ports_match(actual, expected):
        return (f"output {variable.id!r} expects {expected.value_kind}/{expected.unit}, "
                f"got {actual.value_kind}/{actual.unit}")
    return None


def _ports_match(actual: OperatorPort, expected: OperatorPort) -> bool:
    compatible = actual.value_kind == expected.value_kind or (
        expected.value_kind == "mapping" and actual.value_kind in {"artifact", "table"}
    )
    return compatible and actual.unit == expected.unit


def _value_kind(shape: list[str]) -> Literal["scalar", "vector", "matrix", "table", "artifact"]:
    if not shape:
        return "scalar"
    if len(shape) == 1:
        return "vector"
    if len(shape) == 2:
        return "matrix"
    return "table"


def _reference_port(
    reference: str,
    *,
    variables: dict,
    data: dict,
    output_ports: dict[str, OperatorPort],
) -> OperatorPort | None:
    if reference in output_ports:
        return output_ports[reference]
    owner, separator, field = reference.partition(".")
    if separator and owner in data:
        variable = variables.get(field)
        if variable is None:
            return None
        return OperatorPort(value_kind=_value_kind(variable.shape), unit=variable.unit)
    variable = variables.get(reference)
    if variable is None:
        return None
    return OperatorPort(value_kind=_value_kind(variable.shape), unit=variable.unit)


def _artifact_producers(
    invocations: list[OperatorInvocation],
) -> dict[str, str]:
    return {
        artifact: invocation.node_id
        for invocation in invocations
        for artifact in invocation.outputs
    }


def _node_dependencies(
    invocation,
    *,
    node_ids: set[str],
    artifact_producers: dict[str, str],
) -> set[str]:
    dependencies: set[str] = set()
    for reference in invocation.inputs.values():
        producer = artifact_producers.get(reference)
        if producer is not None:
            dependencies.add(producer)
            continue
        owner, separator, _ = reference.partition(".")
        if separator and owner in artifact_producers:
            dependencies.add(artifact_producers[owner])
        elif separator and owner in node_ids:
            dependencies.add(owner)
    return dependencies


def _topological_order(
    invocation_list: list[OperatorInvocation],
    *,
    extra_dependencies: dict[str, set[str]] | None = None,
) -> tuple[list[str] | None, list[str]]:
    invocations = {item.node_id: item for item in invocation_list}
    artifact_producers = _artifact_producers(invocation_list)
    dependencies = {
        node_id: (
            _node_dependencies(
                invocation,
                node_ids=set(invocations),
                artifact_producers=artifact_producers,
            )
            | (extra_dependencies or {}).get(node_id, set())
        )
        for node_id, invocation in invocations.items()
    }
    visiting: set[str] = set()
    visited: set[str] = set()
    stack: list[str] = []
    order: list[str] = []

    def visit(node_id: str) -> list[str]:
        if node_id in visiting:
            start = stack.index(node_id)
            return [*stack[start:], node_id]
        if node_id in visited:
            return []
        visiting.add(node_id)
        stack.append(node_id)
        for dependency in sorted(dependencies[node_id]):
            cycle = visit(dependency)
            if cycle:
                return cycle
        stack.pop()
        visiting.remove(node_id)
        visited.add(node_id)
        order.append(node_id)
        return []

    for node_id in sorted(invocations):
        cycle = visit(node_id)
        if cycle:
            return None, cycle
    return order, []


def _execution_parts(
    subproblem: SolvableModelIR,
    *,
    model_ir_ref: str,
) -> tuple[
    list,
    list[OperatorInvocation],
    IndexedLinearExecutionComponent | None,
    dict[str, str],
]:
    variables = []
    invocations: list[OperatorInvocation] = []
    indexed_component: IndexedLinearExecutionComponent | None = None
    ir_sources: dict[str, str] = {}
    for component_index, component in enumerate(subproblem.execution_components):
        component_path = (
            f"{model_ir_ref}#/subproblems/{subproblem.subproblem_id}"
            f"/execution_components/{component_index}"
        )
        if isinstance(component, OperatorGraphExecutionComponent):
            variables.extend(component.variables)
            for operator_index, invocation in enumerate(component.operators):
                invocations.append(invocation)
                ir_sources[invocation.node_id] = (
                    f"{component_path}/operators/{operator_index}"
                )
            continue
        indexed_component = component
        invocation = OperatorInvocation(
            node_id=component.solver_node_id,
            operator_id="optimization.milp",
            outputs=component.outputs,
        )
        invocations.append(invocation)
        ir_sources[invocation.node_id] = component_path
    return variables, invocations, indexed_component, ir_sources
