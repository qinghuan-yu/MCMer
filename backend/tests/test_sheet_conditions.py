"""The submitted model alone cannot tell us which source conditions were missed."""
import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from app.api.routes import task_manager
from app.guidance.offline_examples import INTEGER
from scripts.verify_workspace import verify_workspace
from test_guided_api import account, client, confirm, create, run_task, sheet, sheet_url, token, upload, url


TOTAL = "x 和 y 的总和不能超过 4。"
STOCK = "x 和 y 分别为甲、乙两种产品的生产件数。每生产一件产品消耗 1 份原料，现有原料共 4 份，生产期间不补货。"


def test_explicit_total_is_part_of_the_suggested_problem(client, account):
    tid = create(client, INTEGER + "\n" + TOTAL)
    state = sheet(client, tid)
    assert state["draft"]["constraints"][-1] == "x + y <= 4"
    rows = state["review"]["items"]
    assert [row["field"] for row in rows] == ["variables", "objective", "constraint", "constraint", "constraint"]
    assert rows[-1]["source"] == TOTAL.rstrip("。")
    assert rows[-1]["current"] == "x + y <= 4" and all(row["status"] == "matched" for row in rows)
    assert confirm(client, tid, state).status_code == 200
    assert run_task(client, tid)["data"]["status"] == "completed"
    assert "目标值 = 22" in client.get(url(tid) + "/delivery").json()["answers"][0]
    assert not account


def test_numbered_variable_names_do_not_split_a_total_at_the_word_and(client, account):
    tid = create(client, "x1 和 x2 为非负整数。最大化 x1 + 2x2。x1 和 x2 的总和至多为 6。")
    state = sheet(client, tid)
    assert state["draft"]["constraints"] == ["x1 + x2 <= 6"]
    assert not pending(state["review"]) and confirm(client, tid, state).status_code == 200
    assert not account


def test_a_half_finished_review_is_savable_but_does_not_grant_confirmation(client, account):
    tid = create(client, INTEGER + "\n每批需要更多原料。")
    state = sheet(client, tid)
    item, = pending(state["review"])
    incomplete = [{**exclude(state["review"], item), "reason": ""}]
    saved = client.put(sheet_url(tid), json={**token(state), "draft": state["draft"], "resolutions": incomplete})
    assert saved.status_code == 200
    restored = sheet(client, tid)
    assert restored["resolutions"] == incomplete
    assert confirm(client, tid, restored, resolutions=incomplete).status_code == 400
    assert not account


def test_implicit_stock_cannot_publish_a_verified_answer_for_the_wrong_question(client, account):
    tid = create(client, INTEGER + "\n" + STOCK)
    state = sheet(client, tid)
    result = confirm(client, tid, state)
    assert result.status_code == 400 and "核对" in result.text
    assert "现有原料共 4 份" in " ".join(state["review_notes"])
    assert not sheet(client, tid)["confirmed"]
    assert "确认" in run_task(client, tid)["data"]["error_message"]
    assert not account


def preview(client, tid, state):
    res = client.post(sheet_url(tid) + "/review", json={**token(state), "draft": state["draft"]})
    assert res.status_code == 200, res.text
    return res.json()


def pending(review):
    return [item for item in review["items"] if item["status"] == "pending"]


def exclude(review, item):
    return dict(key=review["key"], id=item["id"], action="exclude", reason="只试算基础方案，另行核对原料")


def link(review, item, target):
    return dict(key=review["key"], id=item["id"], action="link", target=target)


def test_reviewed_correction_survives_save_unlock_download_and_exact_recalculation(client, account, tmp_path):
    tid = create(client, INTEGER + "\n" + STOCK)
    state = sheet(client, tid)
    state["draft"]["constraints"].append("x + y <= 4")
    review = preview(client, tid, state)
    assert sheet(client, tid)["version"] == state["version"]  # previews cannot commit edits
    names, stock = pending(review)
    assert "分别为甲" in names["source"] and stock["source"] == STOCK.split("。")[1]
    target = next(choice for choice in review["targets"] if "x + y <= 4" in choice)
    domain = next(choice for choice in review["targets"] if "变量" in choice)
    choices = [link(review, names, domain), link(review, stock, target)]
    for wrong in (choices[:1], choices*2, [*choices[:1], link(review, stock, "x + y <= 40")],
                  [*choices[:1], link(review, stock, "约束 1 · x + 7y <= 17.5")]):
        assert confirm(client, tid, state, resolutions=wrong).status_code == 400
    saved = client.put(sheet_url(tid), json={**token(state), "draft": state["draft"], "resolutions": choices})
    assert saved.status_code == 200
    task_manager.cleanup(tid)
    restored = sheet(client, tid)
    assert restored["resolutions"] == choices and restored["review"] == review
    assert confirm(client, tid, restored, resolutions=choices).status_code == 200
    locked = sheet(client, tid)
    assert locked["confirmed"] and locked["resolutions"] == choices
    editable = client.post(sheet_url(tid) + "/edit", json=token(locked)).json()
    assert editable["resolutions"] == choices
    for patch in ({"objective": "x + y"}, {"constraints": state["draft"]["constraints"][:-1]}):
        stale = confirm(client, tid, editable, draft={**state["draft"], **patch}, resolutions=choices)
        assert stale.status_code == 400 and "核对" in stale.text
    assert confirm(client, tid, editable, resolutions=choices).status_code == 200
    assert run_task(client, tid)["data"]["status"] == "completed"
    result = client.get(url(tid) + "/delivery").json()
    assert "目标值 = 22" in result["answers"][0]
    assert result["confirmation"]["resolutions"] == choices
    response = client.get(url(tid) + "/workspace.zip")
    path = tmp_path / "reviewed.zip"
    path.write_bytes(response.content)
    with ZipFile(path) as archive:
        record = json.loads(archive.read("inputs/confirmed/decision.json"))
        assert record["version"] == "2" and record["resolutions"] == choices
        assert record["review"] == review
        assert "人工关联" in archive.read("guidance.md").decode()
    receipt = verify_workspace(path, expected_sha256=response.headers["X-Workspace-SHA256"])
    assert receipt["passed"] and receipt["calculations"][0]["objective"] == "22"
    assert not account


@pytest.mark.parametrize("extra", [
    "仓库只剩四份原料。", "两件甲配一件乙出售。", "x 为偶数。", "原料按批供应，且周末停工。",
    "Each batch consumes one unit of stock. Only four units remain.", "x＜3。", "x 和 y 中至多一个为正。",
    "x 和 y 的总和不能超过 4，且两者不能同时取正数。", "额外要求：x + y ≤ 4 或 x = 3。",
])
def test_unparsed_words_never_disappear_even_without_a_keyword(client, account, extra):
    tid = create(client, INTEGER + "\n" + extra)
    state = sheet(client, tid)
    assert pending(state["review"])
    assert confirm(client, tid, state).status_code == 400 and not account


def test_identical_sentences_have_distinct_ids_and_exclusions_are_auditable(client, account):
    tid = create(client, INTEGER + "\n仓库即将断货。仓库即将断货。")
    state = sheet(client, tid)
    first, second = pending(state["review"])
    assert first["source"] == second["source"] and first["id"] != second["id"]
    choices = [exclude(state["review"], item) for item in (first, second)]
    for bad in ({"reason": "  "}, {"id": 999}, {"key": "0"*64}):
        assert confirm(client, tid, state, resolutions=[choices[0], {**choices[1], **bad}]).status_code == 400
    assert confirm(client, tid, state, resolutions=choices).status_code == 200
    assert run_task(client, tid)["data"]["status"] == "completed"
    delivery = client.get(url(tid) + "/delivery").json()
    assert "未纳入" in delivery["confirmation"]["note"]
    assert "未纳入" in client.get(url(tid) + "/guidance.md").content.decode()
    assert "目标值 = 23" in delivery["answers"][0] and not account


def test_removing_matched_limit_or_changing_type_requires_explicit_review(client, account):
    tid = create(client, INTEGER + "\n" + TOTAL)
    state = sheet(client, tid)
    state["draft"]["constraints"].pop()
    missing, = pending(preview(client, tid, state))
    assert "总和" in missing["source"]
    assert confirm(client, tid, state).status_code == 400
    state["draft"]["constraints"].reverse()
    assert pending(preview(client, tid, state)) == [missing]
    assert upload(client, tid).status_code == 200
    changed = sheet(client, tid)
    changed["draft"] = dict(kind="regression", filename="a.csv", sheet="", x="temp", y="height")
    assert pending(preview(client, tid, changed))
    assert confirm(client, tid, changed).status_code == 400 and not account


def test_regression_subset_cannot_be_mapped_to_the_whole_table_and_edits_expire_on_replacement(client, account):
    tid = create(client, "拟合直线，temp 为自变量，height 为响应变量。仅使用前两行。")
    assert upload(client, tid, body=b"temp,height\n1,2\n3,4\n5,200\n").status_code == 200
    state = sheet(client, tid)
    review = state["review"]
    item, = pending(review)
    assert "仅使用前两行" in item["source"] and not review["targets"]
    assert confirm(client, tid, state).status_code == 400
    assert confirm(client, tid, state, resolutions=[link(review, item, "全部观测")]).status_code == 400
    choices = [exclude(review, item)]
    saved = client.put(sheet_url(tid), json={**token(state), "draft": state["draft"], "resolutions": choices}).json()
    assert upload(client, tid, body=b"temp,height\n1,2\n3,4\n5,10\n").status_code == 200
    refreshed = sheet(client, tid)
    assert not refreshed["resolutions"] and refreshed["review"]["key"] != review["key"]
    assert confirm(client, tid, saved, resolutions=choices).status_code == 409
    assert confirm(client, tid, refreshed, resolutions=choices).status_code == 400 and not account


def test_pending_and_execution_recheck_human_decisions(client, account):
    tid = create(client, INTEGER + "\n仓库即将断货。")
    state = sheet(client, tid)
    review = state["review"]
    choices = [exclude(review, pending(review)[0])]
    assert confirm(client, tid, state, resolutions=choices).status_code == 200
    record = task_manager.get_task(tid)["model_confirmation"]
    task_manager.update_task_fields(tid, model_confirmation={**record, "resolutions": []})
    assert not sheet(client, tid)["confirmed"]
    assert run_task(client, tid)["type"] == "error"
    assert not (Path(task_manager.get_task(tid)["work_dir"]) / "execution_manifest.json").exists()
    assert not account


def test_stock_limit_cannot_be_waived_by_pointing_at_variable_names(client, account):
    tid = create(client, INTEGER + "\n" + STOCK)
    state = sheet(client, tid)
    review = state["review"]
    names, stock = pending(review)
    domain = next(t for t in review["targets"] if "变量" in t)
    assert domain in names["allowed"] and domain not in stock["allowed"]
    bogus = [link(review, item, domain) for item in (names, stock)]
    assert confirm(client, tid, state, resolutions=bogus).status_code == 400
    assert not account


def test_ai_proposal_cannot_silently_change_a_limit_or_replace_local_review(client, account):
    from app.guidance.model_sheet import suggest_draft

    tid = create(client, INTEGER + "\n" + TOTAL)
    state = sheet(client, tid)
    proposal = suggest_draft(INTEGER, [])
    proposal["constraints"].append("x + y <= 400")
    task_manager.update_task_fields(tid, model_suggestion={"source_digest": state["source_digest"], "draft": proposal})
    proposed = sheet(client, tid)
    assert proposed["origin"] == "ai" and proposed["draft"] == proposal
    assert confirm(client, tid, proposed).status_code == 400
    assert "总和" in pending(proposed["review"])[0]["source"]
    assert confirm(client, tid, proposed, draft=state["draft"]).status_code == 200
    assert not account


@pytest.mark.parametrize("text", [
    "x,y 为非负整数，最大化 x + 10y，x + 7y ≤ 17.5，x ≤ 3.5。",
    "x、y 为非负整数。最大化 x + 10y。x + 7y ≤ 17.5 且 x ≤ 3.5。",
])
def test_explicit_clauses_and_comma_separated_variable_names_remain_directly_confirmable(client, account, text):
    tid = create(client, text)
    state = sheet(client, tid)
    assert not pending(state["review"])
    assert state["draft"]["constraints"] == ["x + 7y <= 17.5", "x <= 3.5"]
    assert confirm(client, tid, state).status_code == 200 and not account


@pytest.mark.parametrize("extra", [
    "周日的数据不参与计算。", "只要前半段。", "先对数据取对数。", "若温度过高则忽略对应行。",
    "拟合带截距的直线 temp = a + b × height。", "用原表所有数据，单独拟合两条线。",
])
def test_additional_line_instructions_do_not_inherit_approval_from_the_known_roles(client, account, extra):
    tid = create(client, "拟合直线，temp 为自变量，height 为响应变量。" + extra)
    assert upload(client, tid).status_code == 200
    state = sheet(client, tid)
    assert pending(state["review"]) and confirm(client, tid, state).status_code == 400
    assert not account


def test_review_is_rederived_from_the_source_on_replay_even_when_math_has_not_changed(client, account):
    from app.guidance.confirmation import DECISION, load_confirmation

    tid = create(client, INTEGER + "\n" + TOTAL)
    state = sheet(client, tid)
    assert confirm(client, tid, state).status_code == 200
    assert run_task(client, tid)["data"]["status"] == "completed"
    root = Path(task_manager.get_task(tid)["work_dir"])
    path = root / DECISION
    record = json.loads(path.read_bytes())
    record["review"]["items"].pop()
    path.write_text(json.dumps(record), encoding="utf8")
    with pytest.raises(ValueError, match="核对"):
        load_confirmation(root)
    assert not account


@pytest.mark.parametrize("name, expected", [
    ("cutting", ("多问", "次序", "单个", "线性")),
    ("pails", ("非负整数", "目标", "约束", "手动")),
])
def test_empty_public_drafts_explain_scope_instead_of_a_variable_syntax_error(client, account, name, expected):
    original = Path(__file__).parents[1] / "app/guidance/examples/public_cases" / name / "question.txt"
    tid = create(client, original.read_text(encoding="utf8"))
    state = sheet(client, tid)
    hint = state["review"]["hint"]
    assert all(term in hint for term in expected), hint
    result = confirm(client, tid, state)
    assert result.status_code == 400 and hint in result.text and "变量名" not in result.text
    assert not sheet(client, tid)["confirmed"] and not account


@pytest.mark.parametrize("question,phrase", [
    ("最大化 x*y。x、y 为非负整数。x+y ≤ 5。", "线性目标"),
    ("x 是非负整数。最大化 x。最小化 x。x <= 3。", "一个线性目标"),
    ("拟合直线，只用前五行。", "全部"),
    ("最大化 x。x ≤ 3。" * 51, "编辑容量"),
])
def test_support_hint_precedes_generic_field_errors(client, account, question, phrase):
    tid = create(client, question)
    state = sheet(client, tid)
    assert phrase in state["review"]["hint"]
    assert phrase in confirm(client, tid, state).text and not account


def test_explicitly_interpreted_manual_public_example_is_still_editable_and_verifiable(client, account, tmp_path):
    root = Path(__file__).parents[1] / "app/guidance/examples/public_cases/pails"
    tid = create(client, "", expect_files=True)
    response = client.post(url(tid) + "/upload", data={"purpose": "question_source"},
                           files={"file": ("question.txt", (root / "question.txt").read_bytes())})
    assert response.status_code == 200
    state = sheet(client, tid)
    state["draft"] = dict(kind="integer", variables=["s", "m"], sense="maximize", objective="26s + 783m",
                          constraints=["26s + 783m <= 882"])
    review = preview(client, tid, state)
    assert not review["hint"] and 3 <= len(pending(review)) <= 12
    assert confirm(client, tid, state).status_code == 400
    choices = []
    for item in pending(review):
        words = item["source"]
        if "overflow" in words or "26 783 882" in words:
            label = "约束"
        elif "maximum" in words:
            label = "目标"
        elif "pails of integer sizes" in words or "operations" in words:
            label = "变量"
        else:
            choices.append(dict(key=review["key"], id=item["id"], action="exclude", reason="题号、文件名或输入输出格式"))
            continue
        choices.append(link(review, item, next(t for t in item["allowed"] if t.startswith(label))))
    assert confirm(client, tid, state, resolutions=choices).status_code == 200
    assert run_task(client, tid)["data"]["status"] == "completed"
    delivery = client.get(url(tid) + "/delivery").json()
    assert "目标值 = 861" in delivery["answers"][0]
    response = client.get(url(tid) + "/workspace.zip")
    path = tmp_path / "manual-pails.zip"
    path.write_bytes(response.content)
    receipt = verify_workspace(path, expected_sha256=response.headers["X-Workspace-SHA256"])
    assert receipt["passed"] and receipt["calculations"][0]["objective"] == "861" and not account
