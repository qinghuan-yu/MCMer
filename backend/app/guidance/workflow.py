"""Public orchestration boundary for guidance generation."""

from __future__ import annotations

from functools import partial
from pathlib import Path
from typing import AsyncGenerator

from app.core.llm.llm import LLM
from app.core.workflow_budget import resolve_workflow_budget
from app.guidance.modeler import LLMModeler
from app.guidance.reviewer import LLMModelReviewer
from app.guidance.decomposer import LLMProblemDecomposer
from app.guidance.model_ir_compiler import ModelIRCompiler
from app.guidance.operator_catalog import build_default_operator_registry
from app.guidance.operator_execution import OperatorGraphExecutor
from app.guidance.pipeline import GuidancePipeline
from app.guidance.stages import CalculationStage, DecompositionStage, ModelingStage, ModelReviewStage, SourceStage
from app.guidance.source_adjudication import LLMSourceAdjudicator
from app.guidance.guidance_stage import GuidanceStage
from app.guidance.verification_stage import ResultVerificationStage
from app.schemas.enums import TaskStatus
from app.schemas.response import TaskResult
from app.services.config_manager import config_manager
from app.services.source_ingest import ingest_pasted_question
from app.services.task_service import task_manager


def build_default_guidance_pipeline(workflow_mode: str = "standard", *, example_task=None, confirmed_root=None) -> GuidancePipeline:
    operator_registry = build_default_operator_registry()
    if confirmed_root is not None:
        from app.guidance.confirmed_model import ConfirmedModel
        confirmed = ConfirmedModel(confirmed_root, operator_registry)
        return _pipeline(
            operator_registry,
            decomposition_stage=DecompositionStage(decomposer=confirmed),
            source_stage=SourceStage(source_adjudicator=LLMSourceAdjudicator(None)),
            modeling_stage=ModelingStage(modeler=confirmed),
            model_review_stage=ModelReviewStage(reviewer=confirmed),
        )
    transport = LLM
    if example_task is not None:
        from app.guidance.offline_examples import ExampleReplies
        from app.guidance.public_examples import RECEIPTS, PublicCase, PublicReplies
        from app.guidance.provenance import record_example
        record_example(example_task)
        if example_task["offline_example"] in RECEIPTS:
            case = PublicCase.load(example_task["offline_example"])
            case.check_task(example_task)
            transport = partial(PublicReplies, case)
        else:
            transport = partial(ExampleReplies, example_task)
    budget = resolve_workflow_budget(workflow_mode)
    guidance_budget = budget.guidance
    decomposition_llm = transport(
        model=config_manager.get_effective_model("COORDINATOR_MODEL"),
        temperature=0.1,
        max_tokens=guidance_budget.structure_tokens.initial,
        request_timeout=guidance_budget.decomposition,
    )
    modeling_llm = transport(
        model=config_manager.get_effective_model("MODELER_MODEL"),
        temperature=0.15,
        max_tokens=guidance_budget.architecture_tokens.initial,
        request_timeout=max(
            guidance_budget.architecture,
            guidance_budget.indexed_core,
            guidance_budget.indexed_constraints,
        ),
    )
    review_llm = transport(
        model=config_manager.get_effective_model("MODELER_MODEL"),
        temperature=0.0,
        max_tokens=guidance_budget.review_tokens.initial,
        request_timeout=guidance_budget.review,
    )
    return _pipeline(
        operator_registry,
        decomposition_stage=DecompositionStage(decomposer=LLMProblemDecomposer(
            decomposition_llm,
            request_timeout=guidance_budget.decomposition,
            structure_token_budget=guidance_budget.structure_tokens,
            facts_token_budget=guidance_budget.facts_tokens,
        )),
        source_stage=SourceStage(source_adjudicator=LLMSourceAdjudicator(
            review_llm,
            request_timeout=guidance_budget.review,
            token_budget=guidance_budget.review_tokens,
        )),
        modeling_stage=ModelingStage(modeler=LLMModeler(
            modeling_llm,
            registry=operator_registry,
            architecture_timeout=guidance_budget.architecture,
            indexed_core_timeout=guidance_budget.indexed_core,
            indexed_constraints_timeout=guidance_budget.indexed_constraints,
            architecture_token_budget=guidance_budget.architecture_tokens,
            indexed_core_token_budget=guidance_budget.indexed_core_tokens,
            indexed_constraints_token_budget=guidance_budget.indexed_constraints_tokens,
        )),
        model_review_stage=ModelReviewStage(reviewer=LLMModelReviewer(
            review_llm,
            request_timeout=guidance_budget.review,
            token_budget=guidance_budget.review_tokens,
        )),
    )


def _pipeline(operator_registry, *, decomposition_stage, source_stage, modeling_stage, model_review_stage):
    return GuidancePipeline(
        decomposition_stage=decomposition_stage, source_stage=source_stage,
        modeling_stage=modeling_stage, model_review_stage=model_review_stage,
        calculation_stage=CalculationStage(
            compiler=ModelIRCompiler(registry=operator_registry),
            executor=OperatorGraphExecutor(registry=operator_registry),
        ),
        result_verification_stage=ResultVerificationStage(),
        guidance_stage=GuidanceStage(),
    )


async def run_guidance_workflow(task_id: str, task: dict) -> AsyncGenerator[dict, None]:
    """Run guidance without entering the historical paper workflow."""
    task_manager.update_status(task_id, TaskStatus.RUNNING)
    try:
        # 在恢复仅有文字的旧任务时，沿用与新建任务相同的原件登记方式。
        if source_fields := ingest_pasted_question(task):
            task_manager.update_task_fields(task_id, **source_fields)
            task.update(source_fields)
        options = {"example_task": task} if task.get("offline_example") else {}
        if task.get("modeling_mode") == "guided":
            from app.guidance.confirmation import prepare_confirmed_task
            task = prepare_confirmed_task(task)
            options = {"confirmed_root": Path(task["work_dir"])}
        async for payload in build_default_guidance_pipeline(
            str(task.get("workflow_mode") or "standard"), **options
        ).run(task_id, task):
            if payload.get("type") == "result":
                status = (payload.get("data") or {}).get("status")
                if status not in {"completed", "partial", "blocked", "failed", "cancelled"}:
                    raise ValueError("工作流未返回可识别的终态，请检查执行记录。")
                task_manager.update_status(task_id, TaskStatus(status))
                yield payload
                return
            yield payload
        raise RuntimeError("工作流中断，未收到最终结果。请检查执行记录。")
    except Exception as exc:
        task_manager.update_status(task_id, TaskStatus.FAILED)
        yield {
            "type": "result",
            "data": TaskResult(
                task_id=task_id,
                status="failed",
                task_type="guidance",
                primary_artifact_type="guidance",
                work_dir=str(task.get("work_dir") or ""),
                error_message=str(exc),
                error_code="GUIDANCE_PIPELINE_FAILED",
                error_type="guidance_pipeline",
            ).model_dump(),
        }
