"""A draft is editable data. It must not run a solver or guess missing user decisions."""
from pathlib import Path
from shutil import copyfile

from openpyxl import Workbook
import pytest

from app.guidance.offline_examples import INTEGER, LINE, WORKBOOK

SAMPLES = Path(__file__).parent / "fixtures/independent_samples"


def question(case):
    return (SAMPLES / case / "question.txt").read_text(encoding="utf-8")


def test_local_draft_extracts_public_program_and_edits_without_solving(tmp_path, monkeypatch):
    from app.guidance import model_sheet as sheets
    from app.guidance.operator_runtimes import milp

    monkeypatch.setattr(milp, "milp", lambda **kw: pytest.fail("premature solve"))
    draft = sheets.suggest_draft(question("cp_sat"), [])
    assert draft["kind"] == "integer" and draft["variables"] == ["x", "y", "z"]
    assert draft["sense"] == "maximize" and len(draft["constraints"]) == 3
    model = sheets.review_draft(tmp_path, draft)
    assert model.objective == [2, 2, 3]
    assert model.rows == [([1, 3.5, 1.5], "<=", 25), ([3, -5, 7], "<=", 45), ([5, 2, -6], "<=", 37)]
    draft["constraints"][2] = "5*x + 2*y − 6*z ≤ 36"
    assert sheets.review_draft(tmp_path, draft).rows[-1][-1] == 36
    assert model.rows[-1][-1] == 37
    assert not list(tmp_path.iterdir())


def test_two_inequalities_on_one_line_and_signed_decimal_objectives(tmp_path):
    from app.guidance.model_sheet import review_draft, suggest_draft

    first = review_draft(tmp_path, suggest_draft(INTEGER, []))
    assert first.objective == [1, 10] and first.rows == [([1, 7], "<=", 17.5), ([1, 0], "<=", 3.5)]
    text = "u, v are non-negative integers. Minimize -0.2u + .5v. Subject to u + v = 9 and u >= 3."
    second = review_draft(tmp_path, suggest_draft(text, []))
    assert second.sense == "minimize" and second.objective == [-0.2, 0.5]
    assert second.rows == [([1, 1], "=", 9), ([1, 0], ">=", 3)]


@pytest.mark.parametrize("change", [
    {"variables": ["x", "x"]}, {"variables": ["x", "y", "多"]},
    {"variables": ["x", "y", "z"]}, {"objective": "x*y"}, {"objective": "x+3"},
    {"objective": "x+z"}, {"objective": "x-x"}, {"objective": "x\n-y"},
    {"objective": "x + 0.3000000000000000000000001y"},
    {"constraints": ["x <= 2 <= y"]}, {"constraints": ["x > 4"]},
    {"constraints": ["x < 4", "y <= 2"]}, {"constraints": ["x+y <= 3.5 kg"]},
    {"constraints": []}, {"constraints": ["x >= 0", "y>=0"]},
    {"constraints": ["x+y<=-1"]}, {"constraints": ["x+y <= 10000000"]},
    {"some_other_field": True}, {"sense": "unknown"},
])
def test_incomplete_or_unsupported_model_is_returned_for_editing(tmp_path, change):
    from app.guidance.model_sheet import review_draft, suggest_draft

    with pytest.raises(ValueError):
        review_draft(tmp_path, {**suggest_draft(INTEGER, []), **change})


def test_unknown_task_and_two_objectives_have_no_invented_goal():
    from app.guidance.model_sheet import suggest_draft

    for text in ("请安排这次活动", "最大化 x。最小化 y。x + y ≤ 3。", "最大化 x * y。x+y ≤ 3。"):
        assert not suggest_draft(text, [])["objective"]


def test_csv_preview_and_actual_choice_of_columns(tmp_path):
    from app.guidance.model_sheet import review_draft, suggest_draft, table_options

    data = tmp_path / "data"
    data.mkdir()
    copyfile(SAMPLES / "cars/cars.csv", data / "cars.csv")
    table, = table_options(tmp_path)
    assert table["filename"] == "cars.csv" and table["sheet"] == ""
    assert table["columns"] == ["speed", "dist"] and table["count"] == 50
    assert 1 <= len(table["preview"]) <= 5
    draft = suggest_draft(question("cars"), [table])
    assert draft == {"kind": "regression", "filename": "cars.csv", "sheet": "", "x": "speed", "y": "dist"}
    assert review_draft(tmp_path, draft).count == 50
    reverse = review_draft(tmp_path, {**draft, "x": "dist", "y": "speed"})
    assert (reverse.x, reverse.y) == ("dist", "speed")
    for update in ({"x": "dist"}, {"y": "wrong"}, {"sheet": "sample"}, {"filename": "../cars.csv"}):
        with pytest.raises(ValueError):
            review_draft(tmp_path, {**draft, **update})


def test_workbook_selection_and_unknown_column_order(tmp_path):
    from app.guidance.model_sheet import suggest_draft, table_options, review_draft

    data = tmp_path / "data"
    data.mkdir()
    copyfile(WORKBOOK, data / WORKBOOK.name)
    book = Workbook()
    book.active.title = "原始数据"
    book.active.append(["编号", "温度", "耗电量"])
    for row in [(1, 15, 20), (2, 16, 32)]:
        book.active.append(row)
    book.create_sheet("空表")
    book.save(data / "附件.xlsx")
    book.close()
    tables = table_options(tmp_path)
    assert len(tables) == 2
    assert review_draft(tmp_path, suggest_draft(LINE, tables)).count == 11
    other = suggest_draft("附件.xlsx 选择工作表 原始数据，耗电量是响应变量，温度是自变量。拟合直线。", tables)
    assert (other["sheet"], other["x"], other["y"]) == ("原始数据", "温度", "耗电量")
    assert review_draft(tmp_path, other).count == 2
    ambiguous = suggest_draft("拟合一条直线", tables)
    assert not ambiguous["filename"] and not ambiguous["x"] and not ambiguous["y"]


@pytest.mark.parametrize("rows", ["1,2\n,3", "1,2\n1,3", "1,2\n2,foo", "1,2", "1,2\n2,3,4", "1,2\n2,NaN"])
def test_incomplete_constant_or_non_numeric_data_does_not_reach_solver(tmp_path, rows):
    from app.guidance.model_sheet import review_draft

    (tmp_path / "data").mkdir()
    (tmp_path / "data/a.csv").write_text("x,y\n" + rows, encoding="utf-8")
    with pytest.raises(ValueError):
        review_draft(tmp_path, {"kind": "regression", "filename": "a.csv", "sheet": "", "x": "x", "y": "y"})


@pytest.mark.parametrize("field", ["objective", "constraints"])
def test_extreme_decimal_gives_an_editable_error_instead_of_overflow(tmp_path, field):
    from app.guidance.model_sheet import review_draft, suggest_draft

    digits = "9" * 400
    draft = suggest_draft(INTEGER, [])
    draft[field] = digits + "x" if field == "objective" else ["x + y <= " + digits]
    with pytest.raises(ValueError, match="精度|单位"):
        review_draft(tmp_path, draft)


def test_corrupt_sheet_xml_does_not_hide_other_available_data(tmp_path):
    from zipfile import ZipFile
    from app.guidance.model_sheet import table_options

    data = tmp_path / "data"
    data.mkdir()
    with ZipFile(data / "broken.xlsx", "w") as book:
        book.writestr("[Content_Types].xml", "<Types>")
    copyfile(SAMPLES / "cars/cars.csv", data / "cars.csv")
    assert [t["filename"] for t in table_options(tmp_path)] == ["cars.csv"]


@pytest.mark.parametrize("text", [
    "最大化 " + " + ".join(f"x{i}" for i in range(31)),
    "最大化 x。 " + "x <= 3。" * 51,
    "最大化 " + "x" * 41,
    "最大化 " + "1" * 5000 + "x。",
    "最大化 x。x <= " + "1" * 601 + "。",
], ids=["variables", "rows", "name", "objective", "bound"])
def test_local_proposal_cannot_overflow_the_editor_or_silently_truncate_limits(text):
    from app.guidance.model_sheet import DRAFT, suggest_draft

    draft = DRAFT.validate_python(suggest_draft(text, []))
    assert not draft.objective and not draft.variables and not draft.constraints
