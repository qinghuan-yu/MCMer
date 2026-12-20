"""A team's formula is one reviewed proposal in the existing evidence workflow."""
from copy import deepcopy
import json
from pathlib import Path

from openpyxl import Workbook
import pytest

from app.guidance.confirmation import confirm_sheet, load_confirmation, pending_confirmation, source_digest
from app.guidance.confirmed_model import check_equivalence
from app.guidance.model_ir import ModelIR
from app.guidance.model_ir_compiler import ExecutionPlan
from app.guidance.model_sheet import table_options
from app.guidance.model_validators import build_default_model_validator_registry, validate_output_identity
from app.guidance.review_plan import make_plan
from app.guidance.sheet_review import Link, compare_plan
from app.services.guidance_delivery import delivery_summary
from app.services.source_ingest import ingest_pasted_question
from scripts.verify_workspace import verify_workspace
from test_confirmed_model import run, receipt
from test_guided_api import account, client, create, run_task, sheet, sheet_url, token, upload, url
from test_result_review import decide, delivery
from test_review_plan import consent

QUESTION = "按已标定的第一分量和连续折线模型分解总量，核对取值和误差。"
EQUATIONS = "甲@1 = 2 + 0.5*t\n乙 = a+b*t+c*max(t-k,0)"
DRAFT = dict(kind="formula", filename="series.csv", sheet="", x="time", y="response",
             equations=EQUATIONS, grid="1:6", bounds="b>=0,c<=0", points="2,6")


def series(turn=3):
    return [(i, 1.5+.5*i+5+i*.8-1.2*max(0,i-turn)) for i in range(8)]


def task_inputs(root, *, rows=None, text=QUESTION, book=False):
    (root / "data").mkdir(parents=True)
    rows = [("time","response"), *(rows or series())]
    draft = dict(DRAFT)
    if book:
        xls = Workbook()
        xls.active.append(rows[0])
        for i in range(8):
            xls.active.append((i, i+50))
        page = xls.create_sheet("测量值")
        for row in rows:
            page.append(row)
        page.cell(10, 4).number_format = "0.0"
        xls.save(root / "data/tables.xlsx")
        draft.update(filename="tables.xlsx", sheet="测量值")
    else:
        (root / "data/series.csv").write_bytes("".join(f"{x},{y}\n" for x,y in rows).encode())
    task = dict(task_id=root.name, work_dir=str(root), task_type="guidance", status="pending",
                source_question=text, question=text, modeling_mode="guided", review_requests=3)
    task.update(ingest_pasted_question(task))
    return task, draft


def prepare(task, draft):
    root = Path(task["work_dir"])
    digest = source_digest(task)
    plan = make_plan(root, digest, draft, task["question"])
    assert plan.ready, plan.reason
    _, _, review = compare_plan(task["question"], table_options(root), digest, draft)
    assert review.items and all(i.status=="pending" and i.allowed for i in review.items)
    links = [Link(key=review.key, id=i.id, action="link", target=i.allowed[0]) for i in review.items]
    return digest, plan, links


def accept(task,draft):
    digest, plan, links = prepare(task, draft)
    task.update(model_plan=plan.model_dump(), model_confirmation=confirm_sheet(task, draft, digest, links, plan=plan))
    return task


def solve(tmp_path, monkeypatch, **options):
    task,draft=task_inputs(tmp_path, **options)
    accept(task,draft)
    event=run(task,monkeypatch)
    assert event["status"]=="completed",event
    return dict(task,status="completed")


def test_no_calculation_before_approval_or_silent_source_mapping(tmp_path):
    task,draft=task_inputs(tmp_path,text=QUESTION+"\n不能删除观测。")
    digest,plan,links=prepare(task,draft)
    assert "甲@1" in plan.scope and "b>=0" in plan.scope and "1:6" in plan.scope
    assert len(links)==2
    with pytest.raises(ValueError,match="核对"):
        confirm_sheet(task,draft,digest,links[:1],plan=plan)
    changed=dict(draft,bounds="a>=0")
    with pytest.raises(ValueError,match="改变|不符|失效"):
        confirm_sheet(task,changed,digest,links,plan=plan)
    accept(task,draft)
    assert pending_confirmation(task).draft.equations==EQUATIONS
    assert not (tmp_path/"execution_manifest.json").exists()
    (tmp_path/"data/series.csv").write_bytes(b"time,response\n0,0\n1,1\n")
    with pytest.raises(ValueError):
        pending_confirmation(task)


@pytest.mark.parametrize("change", [
    {"x":"missing"}, {"x":"response"}, {"points":"7"}, {"sheet":"wrong"}, {"grid":"1:300"},
    {"filename":"../series.csv"}, {"equations":"R=t*p*q"}, {"bounds":"z>=0"},
])
def test_malformed_formula_is_not_ready_for_confirmation(tmp_path,change):
    task,draft=task_inputs(tmp_path)
    plan=make_plan(tmp_path,source_digest(task),dict(draft,**change),QUESTION)
    assert not plan.ready and plan.reason


@pytest.mark.parametrize("book,turn",[(False,3),(True,5)])
def test_confirmed_formula_flows_through_registration_review_and_archive(tmp_path,monkeypatch,book,turn):
    task=solve(tmp_path,monkeypatch,rows=series(turn),book=book)
    delivery=delivery_summary(task)
    result=delivery["formula"]
    assert result["selected"]==turn
    assert result["parameters"]==pytest.approx(dict(a=5,b=.8,c=-1.2))
    assert result["points"][0]["values"]["甲"]==pytest.approx(3)
    assert result["components"]["甲"][2]==pytest.approx(2.5)
    assert len(result["residuals"])==8
    assert delivery["result_review"]["status"]=="pending"
    facts=delivery["result_review"]["facts"]
    assert "甲" in facts["answer"] and "k" in facts["answer"]
    assert "原表" in facts["verification"] and "分量" in facts["limits"]
    assert "带截距直线" not in str(facts)
    report=(tmp_path/"guidance.md").read_text(encoding="utf-8")
    assert "最小二乘" in report and "均方根误差" in report and "甲" in report
    proof,=receipt(tmp_path)["calculations"]
    assert proof["observations"]==8 and proof["selected"]==turn
    assert proof["parameters"]==pytest.approx(result["parameters"])


def test_tampered_values_candidates_and_execution_parameters_cannot_be_accepted(tmp_path,monkeypatch):
    task=solve(tmp_path,monkeypatch)
    model=ModelIR.model_validate_json((tmp_path/"model_ir.json").read_bytes())
    nodes=ExecutionPlan.model_validate_json((tmp_path/"execution_plan.json").read_bytes()).graph.nodes
    value=delivery_summary(task)["formula"]
    registry=build_default_model_validator_registry()
    for path in [("selected",),("rank",),("parameters","a"),("metrics","mae"),("baseline_metrics","rmse"),
                 ("scores",5,"rmse"),("components","甲",2),("points",1,"values","乙"),("predicted",4),
                 ("residuals",0),("observed",5),("x",0)]:
        false=deepcopy(value)
        target=false
        for item in path[:-1]:
            target=target[item]
        target[path[-1]]+=.5
        with pytest.raises(ValueError):
            registry.assess_solution(root=tmp_path,model=model,nodes=nodes,node=nodes[-1],value=false)
    with pytest.raises(ValueError):
        validate_output_identity(nodes[0],value)
    with pytest.raises(ValueError):
        validate_output_identity(nodes[-1],value,projected=True)
    record,sheet=load_confirmation(tmp_path)
    altered=deepcopy(model)
    altered.subproblems[0].execution_components[0].operators[1].parameters["grid"]="1:4"
    with pytest.raises(ValueError):
        check_equivalence(record,sheet,altered)
    nodes[-1].parameters["points"]="1"
    with pytest.raises(ValueError):
        registry.assess_solution(root=tmp_path,model=model,nodes=nodes,node=nodes[-1],value=value)


def test_unidentifiable_components_do_not_reach_numerical_delivery(tmp_path,monkeypatch):
    task,draft=task_inputs(tmp_path)
    accept(task,dict(draft,equations="甲=a+b*t\n乙=c+d*t",grid="",bounds=""))
    event=run(task,monkeypatch)
    assert event["status"]!="completed"
    assert not json.loads((tmp_path/"result_registry.json").read_bytes())["verified_results"]
    assert "辨识" in (tmp_path/"execution_manifest.json").read_text(encoding="utf-8")


@pytest.mark.parametrize("fixed, intercept, slope", [("2+0.4*t", 5, 1.1), ("3+0.3*t", 4, 1.2)])
def test_traffic_table_depends_on_the_assumed_first_branch(client, account, tmp_path, fixed, intercept, slope):
    # 表 1 只有总流量。两组假设都可逐点重构，不能据此认定其中一组是实测支路真值。
    original = Path(__file__).parent / "fixtures/real_attachments/wuyi_traffic_flow/data/附件(Attachment).xlsx"
    tid = create(client, f"只计算表1。假设支路甲为 {fixed}，求支路乙的连续折线和重构误差。", review_requests=3)
    assert upload(client, tid, original.name, original.read_bytes()).status_code == 200
    state = sheet(client, tid)
    draft = dict(kind="formula", filename=original.name, sheet="表1 (Table 1)",
                 x="时间 t (Time t)", y="主路3的车流量 (Traffic flow on the Main road 3)",
                 equations=f"支路甲={fixed}\n支路乙=a+b*t+c*max(t-k,0)", grid="1:58", points="15,45")
    saved = client.put(sheet_url(tid), json={**token(state), "draft": draft})
    assert saved.status_code == 200, saved.text
    current = saved.json()
    assert current["plan"]["ready"], current["plan"]["reason"]
    assert not current["confirmed"]
    review = current["review"]
    item, = review["items"]
    choice = dict(key=review["key"], id=item["id"], action="link", target="本版全部公式及取值条件")
    assert consent(client, tid, current).status_code == 400
    approved = consent(client, tid, current, resolutions=[choice])
    assert approved.status_code == 200, approved.text
    event = run_task(client, tid)
    assert event["data"]["status"] == "completed", event
    result = delivery(client, tid)
    value = result["formula"]
    assert value["selected"] == 30 and len(value["scores"]) == 58
    assert value["parameters"] == pytest.approx(dict(a=intercept, b=slope, c=-2))
    assert len(value["residuals"]) == 60 and max(map(abs, value["residuals"])) < 1e-10
    for point in value["points"]:
        t = point["x"]
        assert point["values"]["支路乙"] == pytest.approx(intercept + slope*t - 2*max(t-30, 0))
    review = result["result_review"]
    assert review["status"] == "pending" and "无法证明分量是真值" in review["facts"]["limits"]
    assert decide(client, tid, review, feedback="测试仅采纳给定假设下的数值。").status_code == 200
    record = client.get(url(tid) + "/review.md")
    assert record.status_code == 200 and fixed in record.text and "k = 30" in record.text
    response = client.get(url(tid) + "/workspace.zip")
    assert response.status_code == 200
    archive = tmp_path / "traffic.zip"
    archive.write_bytes(response.content)
    check = verify_workspace(archive, expected_sha256=response.headers["X-Workspace-SHA256"])
    assert check["passed"], check
    proof, = check["calculations"]
    assert proof["observations"] == 60 and proof["candidate_count"] == 58
    assert proof["selected"] == 30 and proof["parameters"] == pytest.approx(value["parameters"])
    assert not account
