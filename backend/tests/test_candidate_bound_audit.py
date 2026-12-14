"""来源匹配的比较式只授权原模型选择说明中的该比较式。"""
import pytest

from app.artifacts.guidance_audit import build_guidance_audit_report


def unknown(boundary="M≤1000 且 X、Y 为正整数", *, source=r"$1 \leq M \leq 1,000$", fact="1 <= M <= 1000",
            binding=True, outside="", heading="模型选择理由", changed=None):
    from app.guidance.guidance_stage import _candidate_bound_context
    from app.guidance.renderer import candidate_description

    candidate = {"role": "recommended", "id": "plan", "applicability_boundary": boundary}
    sub = {"subproblem_id": "q", "candidate_models": [candidate],
           "fact_bindings": [{"fact_id": "limit", "model_paths": ["/execution_components/0"]}] if binding else []}
    spec = {"locked_facts": [{"fact_id": "limit", "source_refs": ["original#1"], "value": fact,
                               "subproblem_ids": ["q"]}]}
    catalog = {"blocks": [{"source_ref": "original#1", "text": source}]}
    context = _candidate_bound_context(spec, {"subproblems": [sub]}, catalog)
    text = f"## {heading}\n\n{candidate_description(sub, candidate)}\n{outside}"
    if changed:
        text = text.replace(boundary, changed)
    audit = build_guidance_audit_report(guidance_markdown=text, guidance_context={},
        result_registry={"verified_results": [{"value": 42}]}, candidate_bound_context=context)
    return {n for b in audit["blocks"] if b["type"] == "unregistered_numeric_claim" for n in b["numbers"]}


def test_textual_bounds_require_original_block_fact_and_reviewed_candidate():
    assert not unknown()
    assert not unknown("允许区间为 M <= 1000")
    assert not unknown("T≥2030", source=r"T \geq 2030", fact="T >= 2030")


@pytest.mark.parametrize("changes", [
    {"source": "N <= 1000"}, {"source": "M < 1000"}, {"source": "M >= 1000"},
    {"source": "M <= 1000.5"}, {"source": "M <= 1000,500"}, {"source": "M <= 10,00"},
    {"source": "M <= 999"}, {"source": "M <= 1000e2"}, {"fact": "M <= 1200"},
    {"fact": "M >= 1000"}, {"binding": False}, {"changed": "M≤1000 仍须额外假设"},
    {"outside": "## 结论\n最优值 = 1000"}, {"boundary": "M≤1000，利润 = 1000"},
    {"boundary": "M≥1000"}, {"boundary": "M≤1000，N≤1000"}, {"heading": "其他说明"},
    {"source": "2 * M <= 1000"}, {"source": "N + M <= 1000"}, {"source": "4 × M ≤ 1000"},
    {"fact": "M <= 1000 + 1"}, {"fact": "M <= 1000%"}, {"fact": "M <= 1000 / 2"},
    {"source": "M <= 1000 × 2"}, {"source": "M ≤ 1000 万"}, {"boundary": "M≤1000%"},
    {"boundary": "M≤1000 ^ X"}, {"boundary": "M≤1000‰"}, {"boundary": "N ÷ M≤1000"},
])
def test_other_claims_still_need_registered_evidence(changes):
    assert "1000" in unknown(**changes)
