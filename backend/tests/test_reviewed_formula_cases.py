"""Given assumptions, verify registered numbers before simulating adoption.

These scenarios use known data. They are not estimates of contest success rates.
"""
import csv
from fractions import Fraction
from hashlib import sha256
import json
import math
from pathlib import Path

import numpy as np
from openpyxl import load_workbook
import pytest

from scripts.verify_workspace import verify_workspace
from test_guided_api import account, client, create, run_task, sheet, sheet_url, token, upload, url
from test_result_review import decide, delivery
from test_review_plan import consent


FIXTURES = Path(__file__).parent / "fixtures"
BOOK = FIXTURES / "real_attachments/wuyi_traffic_flow/data/附件(Attachment).xlsx"
CARS = FIXTURES / "independent_samples/cars/cars.csv"
INPUTS = json.loads((FIXTURES / "reviewed_formulas/inputs.json").read_bytes())


def run_reviewed(client, question, draft, data, *, blocked=""):
    tid = create(client, question, review_requests=3)
    assert upload(client, tid, draft["filename"], data).status_code == 200
    initial = sheet(client, tid)
    payload = {**token(initial), "draft": draft}
    check = client.post(sheet_url(tid) + "/review", json=payload).json()["formula_preview"]
    assert check["ready"], check["reason"]
    saved = client.put(sheet_url(tid), json=payload).json()
    assert not saved["confirmed"] and saved["plan"]["ready"]
    assert saved["plan"]["scope"] == check["scope"] and saved["plan"]["draft"] == draft
    assert consent(client, tid, saved).status_code == 400
    review = saved["review"]
    assert review["items"] and all(i["status"] == "pending" for i in review["items"])
    links = [{"id": i["id"], "key": review["key"], "action": "link", "target": "本版全部公式及取值条件"}
             for i in review["items"]]
    response = consent(client, tid, saved, resolutions=links)
    assert response.status_code == 200, response.text
    event = run_task(client, tid)
    result = delivery(client, tid)
    if blocked:
        assert event["data"]["status"] != "completed"
        assert not result["answers"] and "formula" not in result and not result.get("result_review")
        assert blocked in "".join(result["missing"])
        assert client.get(url(tid) + "/review.md").status_code == 409
        return
    assert event["data"]["status"] == "completed", result["missing"]
    assert result["result_review"]["status"] == "pending"
    assert result["confirmation"]["draft"] == draft and result["answers"]
    return tid, result


def check_review(client, tid, result, root):
    """No adoption until the independent assertions in the calling test have passed."""
    zip_url = url(tid) + "/workspace.zip"
    download = client.get(zip_url)
    assert download.status_code == 200
    digest = download.headers["X-Workspace-SHA256"]
    assert sha256(download.content).hexdigest() == digest
    filename = root / f"{tid}.zip"
    filename.write_bytes(download.content)
    proof = verify_workspace(filename, expected_sha256=digest)
    assert proof["passed"] and proof["external_digest_checked"], proof
    calc, = proof["calculations"]
    value = result["formula"]
    assert calc["observations"] == len(value["x"])
    assert calc["candidate_count"] == len(value["scores"]) and calc["selected"] == value["selected"]
    response = max(map(abs, value["observed"]))
    assert calc["parameters"] == pytest.approx(value["parameters"], abs=1e-10*response, rel=1e-9)
    assert calc["metrics"] == pytest.approx(value["metrics"], abs=1e-10*response, rel=1e-9)
    review = result["result_review"]
    assert "无法证明分量是真值" in review["facts"]["limits"]
    assert client.get(url(tid) + "/review.md").status_code == 409
    decision = decide(client, tid, review, feedback="测试代审，仅核对指定条件下的计算。")
    assert decision.status_code == 200
    assert delivery(client, tid)["result_review"]["status"] == "accepted"
    record = client.get(url(tid) + "/review.md")
    assert record.status_code == 200 and "测试代审" in record.text
    assert all(line in record.text for line in result["answers"])
    assert client.get(zip_url).content == download.content


def original_series(draft):
    book = load_workbook(BOOK, read_only=True, data_only=False)
    try:
        header, *rows = book[draft["sheet"]].values
        assert header[1:3] == (draft["x"], draft["y"])
        pairs = [(x, y) for _, x, y, *_ in rows if x is not None or y is not None]
        assert [x for x, _ in pairs] == list(range(60))
        return [y for _, y in pairs]
    finally:
        book.close()


def exact_fit(rows, y):
    """Independent decimal normal equations with rational elimination, for small test cases only."""
    columns = list(zip(*rows, strict=True))
    rhs = [Fraction(str(v)) for v in y]
    gram = [[sum(a*b for a, b in zip(u, v, strict=True)) for v in [*columns, rhs]] for u in columns]
    for k, row in enumerate(gram):
        assert row[k] > 0, "the independent columns must have full rank"
        gram[k] = [Fraction(v) / row[k] for v in row]
        for i, other in enumerate(gram):
            if i != k and other[k]:
                gram[i] = [a-other[k]*b for a, b in zip(other, gram[k], strict=True)]
    return [row[-1] for row in gram]


def check_values(value, ys, parts, points, *, tol=1e-9):
    assert value["observed"] == ys
    assert value["components"].keys() == parts.keys()
    for name, series in parts.items():
        np.testing.assert_allclose(value["components"][name], series, atol=tol, rtol=1e-10)
    pred = [sum(row) for row in zip(*parts.values(), strict=True)]
    residuals = [obs-v for obs, v in zip(ys, pred, strict=True)]
    assert value["predicted"] == pytest.approx(pred, abs=tol, rel=1e-10)
    assert value["residuals"] == pytest.approx(residuals, abs=tol, rel=1e-10)
    assert value["metrics"] == pytest.approx({
        "rmse": math.sqrt(math.fsum(r*r for r in residuals)/len(ys)),
        "mae": math.fsum(map(abs, residuals))/len(ys),
        "max_abs_residual": max(map(abs, residuals)),
    }, abs=tol, rel=1e-10)
    assert [point["x"] for point in value["points"]] == list(points)
    for point in value["points"]:
        assert point["values"] == pytest.approx(points[point["x"]], abs=tol, rel=1e-10)


@pytest.mark.parametrize("fixed", [10, 12])
def test_table_two_competing_calibrations_change_the_branches(client, account, tmp_path, fixed):
    assert sha256(BOOK.read_bytes()).hexdigest() == "dc93b1181e52477581ab512c978aa8e625451a9ef523a321cfa5dc1dba6763aa"
    case = INPUTS["traffic2"]
    draft = dict(case["draft"], equations=case["draft"]["equations"].replace("@1=10", f"@1={fixed}"))
    question = case["question"].replace("固定为 10", f"固定为 {fixed}")
    tid, result = run_reviewed(client, question, draft, BOOK.read_bytes())
    value = result["formula"]
    ys = original_series(draft)
    assert value["selected"] == 28
    assert value["parameters"] == pytest.approx(dict(a=15-fixed, b=.6, c=.4, d=1, e=11, f=-3))
    assert [row["k"] for row in value["scores"]] == list(range(24, 33))
    for row in value["scores"]:
        period = int(row["k"])
        matrix = []
        for t in range(60):
            j = t % period
            # The two high windows may wrap around the left end of a period.
            high = int(6 <= j <= 13) + int(18 <= j <= 25 or j+period <= 25)
            matrix.append([1, min(t, 25), max(t-38, 0), min(t, 17), high, int(14 <= j <= 17)])
        rhs = [Fraction(str(y))-fixed-Fraction(35, 2) for y in ys]
        coefficients = exact_fit(matrix, rhs)
        assert min(coefficients[1:4]) >= 0  # the unconstrained minimum is feasible
        errors = [y-sum(a*b for a, b in zip(line, coefficients, strict=True))
                  for y, line in zip(rhs, matrix, strict=True)]
        assert row["rmse"] == pytest.approx(math.sqrt(sum(e*e for e in errors)/60), abs=1e-10)

    def source(t):
        j = t % 28
        return {"支路一": fixed, "支路二": 15-fixed+.6*min(25, t+1)+.4*max(0, t-37),
                "支路三": 10+min(t, 17), "支路四": 18.5 if 6 <= j < 14 or 18 <= j < 26 else
                (4.5 if 14 <= j < 18 else 7.5)}

    parts = {n: [source(t-delay)[n] for t in range(60)] for n, delay in zip(source(0), (1, 1, 0, 0), strict=True)}
    check_values(value, ys, parts, {t: source(t) for t in (15, 45)})
    check_review(client, tid, result, tmp_path)
    assert not account


@pytest.mark.parametrize("case_name", ["traffic3", "traffic4"])
def test_lights_are_conditional_on_the_supplied_windows_and_knots(client, account, tmp_path, case_name):
    case = INPUTS[case_name]
    draft = case["draft"]
    ys = original_series(draft)
    tid, result = run_reviewed(client, case["question"], draft, BOOK.read_bytes())
    value = result["formula"]
    third = case_name == "traffic3"
    starts = range(4 if third else 2, 60, 9)
    n = 3 if third else 1

    def bases(t):
        # Work with arrival timestamps. A branch value at source t arrives at t+1.
        if third:
            u = min(24, max(t, 8))
            shape = [min(10, max(0, 43-t))*(u**i-8**i) for i in (1, 2, 3)]
            road = [1, min(t, 36), max(0, t-48)]
        else:
            shape = [min(20, max(0, t-10)) - 2*min(10, max(0, t-40))]
            road = [1, min(t, 18), max(0, t-36)]
        gate = [v for start in starts for v in (int(start <= t <= start+4), (t-start) if start <= t <= start+4 else 0)]
        return shape + road + gate

    params = exact_fit([bases(i) for i in range(60)], ys)
    assert value["rank"] == len(params) == (20 if third else 18)

    def component(t, start, stop):
        return float(sum(a*b for a, b in zip(bases(t)[start:stop], params[start:stop], strict=True)))

    def totals(t, shift):
        return {"支路一": component(t+shift, 0, n), "支路二": component(t+shift, n, n+3),
                "支路三": component(t, n+3, len(params))}

    parts = {k: [totals(i, 0)[k] for i in range(60)] for k in totals(0, 0)}
    assert min(map(min, parts.values())) > -1e-10
    if not third:
        assert params[0] > 0 and params[1] > 0 and params[2] > 0 and params[3] < 0
    check_values(value, ys, parts, {t: totals(t, 1) for t in (15, 45)})
    assert value["metrics"]["rmse"] == pytest.approx(0 if third else math.sqrt(232.14125061253338/60), abs=1e-9)
    check_review(client, tid, result, tmp_path)
    assert not account


def test_cars_quadratic_without_intercept_matches_rational_solution(client, account, tmp_path):
    assert sha256(CARS.read_bytes()).hexdigest() == "34ca4bbae809dba26de78ca32bd57c74c9d0c501e54735151b9cf3046c922042"
    case = INPUTS["cars"]
    tid, result = run_reviewed(client, case["question"], case["draft"], CARS.read_bytes())
    value = result["formula"]
    with CARS.open(encoding="utf-8", newline="") as data:
        pairs = [(int(r["speed"]), int(r["dist"])) for r in csv.DictReader(data)]
    assert len(pairs) == 50
    xs, ys = map(list, zip(*pairs, strict=True))
    a, b = exact_fit([[x, x*x] for x in xs], ys)
    assert min(a, b) > 0
    assert value["x"] == xs and value["parameters"] == pytest.approx(dict(a=float(a), b=float(b)))
    def distance(t):
        return float(t * (a + b*t))

    check_values(value, ys, {"停车距离": list(map(distance, xs))}, {t: {"停车距离": distance(t)} for t in (10, 20)})
    check_review(client, tid, result, tmp_path)
    assert not account


def table(xs, ys):
    return ("t,y\n" + "".join(f"{x},{y}\n" for x, y in zip(xs, ys, strict=True))).encode()


def columns(equations, *, points="", grid="", bounds=""):
    return dict(kind="formula", filename="observations.csv", sheet="", x="t", y="y", equations=equations,
                grid=grid, bounds=bounds, points=points)


def test_exponential_decay_and_periodic_signal_with_decimal_grid(client, account, tmp_path):
    times = list(range(16))

    def wave(t):
        return [0, 1, 0, -1][t % 4]

    ys = [round(18+35*math.exp(-.25*t)+.65*wave(t), 10) for t in times]
    question = "给定环境温度和正弦干扰周期，用全部测点计算指数冷却的衰减率和各分量，核对误差。"
    draft = columns("环境=18\n冷却=a*exp(-k*t)\n干扰=b*sin(pi*t/2)", points="1,6,13", grid="0.1,0.25,0.4,0.6", bounds="a>=0")
    tid, result = run_reviewed(client, question, draft, table(times, ys))
    value = result["formula"]
    assert value["selected"] == .25 and len(value["scores"]) == 4
    # Recompute each fit from five scalar products, using the exact four-sample sinusoid.
    for score, k in zip(value["scores"], (.1, .25, .4, .6), strict=True):
        data = [(math.exp(-k*t), wave(t), y-18) for t, y in zip(times, ys, strict=True)]
        aa, bb, ab, ay, by = [math.fsum(r[i]*r[j] for r in data) for i, j in [(0,0),(1,1),(0,1),(0,2),(1,2)]]
        det = aa*bb-ab*ab
        a, b = (ay*bb-by*ab)/det, (by*aa-ay*ab)/det
        assert det > 0 and a > 0 and score["k"] == k
        assert score["rmse"] == pytest.approx(math.sqrt(math.fsum((y-a*x-b*w)**2 for x,w,y in data)/16), abs=1e-11)
        if k == .25:
            assert value["parameters"] == pytest.approx({"a": a, "b": b}, abs=1e-11)
            parts = {"环境": [18]*16, "冷却": [a*x for x,_,_ in data], "干扰": [b*w for _,w,_ in data]}
            check_values(value, ys, parts, {t: {key: v[t] for key, v in parts.items()} for t in (1,6,13)})
    check_review(client, tid, result, tmp_path)
    assert not account


def test_fixed_formula_irregular_sampling_and_calibration_error(client, account, tmp_path):
    xs = [0, .2, .9, 1, 1.25, 2.]
    ys = [0, .196, 3.97, 4.9, 7.67, 19.61]
    draft = columns("位移=9.81*t^2/2", points="0.25,1.5")
    tid, result = run_reviewed(client, "按给定重力加速度检验自由落体位移，核对非采样时刻。", draft, table(xs, ys))
    value = result["formula"]
    assert value["parameters"] == {} and not value["scores"]
    check_values(value, ys, {"位移": [4.905*t*t for t in xs]},
                 {.25: {"位移": .3065625}, 1.5: {"位移": 11.03625}})
    check_review(client, tid, result, tmp_path)
    assert not account


def test_low_signal_fit_survives_upload_registration_and_archive(client, account, tmp_path):
    xs = list(range(9))
    ys = [v*1e-15 for v in (0, -2, 0, 3, 4, -3, 1, -3, 1)]
    draft = columns("信号=a+b*t+c*t^2", bounds="a>=0,b>=0,c>=0", points="3,5")
    tid, result = run_reviewed(client, "用非负二次系数拟合含噪的弱信号，仅描述样本内误差。", draft, table(xs, ys))
    value = result["formula"]
    constant = 1e-15/9
    assert value["parameters"] == pytest.approx(dict(a=constant, b=0, c=0), abs=1e-26, rel=1e-10)
    check_values(value, ys, {"信号": [constant]*9}, {t: {"信号": constant} for t in (3, 5)}, tol=1e-26)
    check_review(client, tid, result, tmp_path)
    assert not account


@pytest.mark.parametrize("draft, blocked", [
    (columns("信号=a+b*t+c*max(t-k,0)", grid="1:4"), "并列"),
    (columns("背景=a+b*t\n变化=c+d*t"), "辨识"),
    (columns("信号=log(t-2)"), "无定义"),
])
def test_problematic_numeric_cases_cannot_be_adopted(client, account, draft, blocked):
    run_reviewed(client, "用给定公式检查信号是否能够计算。", draft, table(range(6), [1,3,5,7,9,11]), blocked=blocked)
    assert not account
