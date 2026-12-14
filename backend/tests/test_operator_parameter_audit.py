from app.artifacts.guidance_audit import build_guidance_audit_report
from app.guidance.guidance_rendering.sections import _registered_subproblem_modeling_lines
from app.guidance.guidance_stage import _assumption_number_context


def unbound(*, statement="header_row=0", affected="read.parameters.header_row", value=0,
            node="read", extra="", alter=None, executed=True):
    from app.guidance.guidance_stage import _operator_parameter_context

    op = {"node_id": "read", "operator_id": "data.read_excel_table", "outputs": ["t"],
          "parameters": {"header_row": value, "row_limit": 900}}
    sub = {"subproblem_id": "q", "execution_status": "solvable",
           "execution_components": [{"kind": "operator_graph", "operators": [op]}],
           "assumptions": [{"statement": statement, "source_refs": [], "affected_model_elements": [affected]}],
           "final_answers": [{"id": "answer", "item": "组合"}]}
    model = {"subproblems": [sub]}
    registry = {"verified_results": [{"subproblem_id": "q", "id": "answer", "value": 12}]}
    executed_ids = {node} if executed else set()
    body = "\n".join(_registered_subproblem_modeling_lines({}, model, executed_ids))
    if alter:
        body = body.replace(*alter)
    text = f"## 结论状态登记\n| answer | verified | result | answer | {statement} | condition |\n"
    text += "## 分问题建模步骤\n" + body + "\n" + extra
    audit = build_guidance_audit_report(
        guidance_markdown=text, guidance_context={}, result_registry=registry,
        assumption_number_context=_assumption_number_context({}, model, registry, executed_ids),
        operator_parameter_context=_operator_parameter_context(model, executed_ids),
    )
    return {n for b in audit["blocks"] if b["type"] == "unregistered_numeric_claim" for n in b["numbers"]}


def test_operator_parameters_must_match_the_exact_executed_node_and_location():
    assert not unbound()
    assert "900" in unbound(executed=False)
    assert "900" in unbound(alter=("节点 `read`", "节点 `other`"))
    assert "901" in unbound(alter=("900", "901"))
    assert "900" in unbound(extra="## 结论\n预测值 = 900")


def test_assumption_may_only_use_a_bound_named_assignment():
    assert "0" in unbound(affected="other.parameters.header_row")
    assert "0" in unbound(statement="header_row=0 且估计值 = 0")
    assert "0" in unbound(statement="row_limit=0")
    assert "0" in unbound(value=1)
    assert "0" in unbound(node="other")
    assert "0" in unbound(extra="## 结论\nheader_row=0")
    for expression in ("n + header_row=0", "header_row=0 + n", "header_row=0 × n", "header_row=0%"):
        assert "0" in unbound(statement=expression)
