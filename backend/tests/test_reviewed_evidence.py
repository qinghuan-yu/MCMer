"""End-to-end checks for the experiment's review and numerical boundaries."""
from pathlib import Path

import pytest

from app.guidance.model_sheet import review_draft
from test_guided_api import account, client, create, run_task, sheet, upload, url
from test_result_review import decide, delivery
from test_review_plan import change, consent
from test_reviewed_route import EDGES, QUESTION, ROUTE, route_task


@pytest.mark.parametrize("raw", ["9999999999.999999", "9876543210.345679", "9999999999.000001"])
def test_weights_that_would_silently_merge_distinct_decimals_are_refused(tmp_path, raw):
    route_task(tmp_path, EDGES.replace("A,B,2,", f"A,B,{raw},"))
    with pytest.raises(ValueError, match="精度"):
        review_draft(tmp_path, ROUTE)


@pytest.mark.parametrize("weight,unit", [
    ("距离", "分钟"), ("时间", "公里"), ("时间（分钟）", "秒"), ("行程(km)", "米"),
])
def test_labels_cannot_rescale_or_change_dimensions_of_raw_weights(tmp_path, weight, unit):
    route_task(tmp_path, EDGES.replace("时间", weight) if weight != "距离" else EDGES)
    with pytest.raises(ValueError, match="单位"):
        review_draft(tmp_path, dict(ROUTE, weight=weight, unit=unit))


def test_named_units_can_be_written_in_chinese_without_rescaling(tmp_path):
    route_task(tmp_path, EDGES.replace("距离", "行程(km)"))
    reviewed = review_draft(tmp_path, dict(ROUTE, weight="行程(km)", unit="公里"))
    assert reviewed.draft.unit == "公里"


@pytest.mark.parametrize("addition", ["只走高速公路。", "通行费预算为三元。", "排除 B 路段。", "不走 B。"])
def test_other_routing_requirements_must_be_reviewed(addition, client, account):
    tid = create(client, QUESTION + addition, review_requests=4)
    assert upload(client, tid, "roads.csv", EDGES.encode()).status_code == 200
    state = sheet(client, tid)
    assert any(item["status"] == "pending" and addition[:-1] in item["source"] for item in state["review"]["items"])
    assert consent(client, tid, state).status_code == 400
    assert not account


def test_export_contains_revised_scope_and_original_exclusions_separate_from_facts(client, account):
    from app.api.routes import task_manager

    tid = create(client, QUESTION + "必须经过 B。", review_requests=4)
    assert upload(client, tid, "roads.csv", EDGES.encode()).status_code == 200
    revised = change(client, tid, sheet(client, tid), "改按距离，单位为公里").json()
    check, = [item for item in revised["review"]["items"] if item["status"] == "pending"]
    reason = "仅试算不强制经停的情形。\n# 用户意见"
    resolution = dict(id=check["id"], key=revised["review"]["key"], action="exclude", reason=reason)
    decision = consent(client, tid, revised, resolutions=[resolution])
    assert decision.status_code == 200, decision.text
    assert run_task(client, tid)["data"]["status"] == "completed"
    current = delivery(client, tid)["result_review"]
    assert decide(client, tid, current).status_code == 200
    report = client.get(url(tid) + "/review.md").text
    assert "改按距离，单位为公里" in report and "仅试算不强制经停的情形" in report
    assert "未纳入" in report and "必须经过 B" in report and "原条件已调整" in report
    assert "\n# 用户意见" not in report and "    # 用户意见" in report
    assert "假设" in report and "未核验" in report and "3 公里" in report
    assert str(Path(task_manager.get_task(tid)["work_dir"])) not in report
    assert not account
