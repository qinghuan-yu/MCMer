"""Published inputs and independent checks for the local, user-confirmed workflow."""
import csv
from fractions import Fraction
from hashlib import sha1, sha256
from itertools import combinations, product
import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from app.guidance import workflow
from scripts.verify_workspace import verify_workspace
from test_guidance_text_entry import client, run_task
from test_guided_api import confirm, create, sheet, upload, url
from test_task_model_budget import account


DATA = Path(__file__).parent / "fixtures" / "guided_benchmarks"
KNAPSACKS = [f"mknap1-{k}" for k in range(1, 8)]
REGRESSIONS = ["faithful", "rock"]
PUBLIC = KNAPSACKS + REGRESSIONS
OVER_LIMIT = KNAPSACKS[3:]
DOWNLOADS = [*KNAPSACKS[:3], *REGRESSIONS, "cp_sat", "cars", "original", "revised"]
CONTROLS = [f"integer-{i:02d}" for i in range(36)] + [f"line-{i:02d}" for i in range(24)]


def test_public_source_bytes_and_existing_controls_are_pinned():
    sources = read_json("sources.json")
    records = read_json("receipts.json")
    assert sha256((DATA / "receipts.json").read_bytes()).hexdigest() == (
        "63f75047d5d8654178e7fb2b0a287eb6584203cf37244327e101faceb41bc8bd"
    )
    assert sha256((DATA / "sources.json").read_bytes()).hexdigest() == records["source_manifest_sha256"]
    assert list(sources["references"]) == PUBLIC
    assert set(records["downloads"]) == set(DOWNLOADS)
    assert set(records["over_limit"]) == set(OVER_LIMIT)
    assert {f.stem for f in (DATA / "workspaces").glob("*.zip")} == set(DOWNLOADS)
    for filename, digest in sources["input_sha256"].items():
        assert sha256((DATA / filename).read_bytes()).hexdigest() == digest
    raw = (DATA / "mknap1.txt").read_bytes()
    # Recover the six blank lines that each contained a single space upstream.
    lines = raw.splitlines(keepends=True)
    for n in (16, 30, 44, 69, 94, 115):
        assert lines[n - 1] == b"\n"
        lines[n - 1] = b" \n"
    assert sha256(b"".join(lines)).hexdigest() == sources["or_library"]["sha256"]
    for name, blob in [("faithful", "7097a2ae19e1adb5433c82f3e5e823d668bbeaf0"),
                       ("rock", "c2d329f83cd604c11a5555a956122b2041b0bdd7")]:
        raw = (DATA / "inputs" / f"{name}.csv").read_bytes()
        assert sha1(f"blob {len(raw)}\0".encode() + raw).hexdigest() == blob
    inputs = (DATA / "controls.json").read_bytes()
    outputs = (DATA / "controls-receipt.json").read_bytes()
    assert sha256(inputs).hexdigest() == "09a32b733ed55eb2c8cc2b4f3bec232ad021f7b9ceeb236132737d6a0bc6cd6b"
    assert sha256(outputs).hexdigest() == "4c415ef43dc3a4e3cdd6676283514486f5ffaa16d784cbdc3ede6ba3a9a2a02f"
    assert [i["case"] for i in json.loads(inputs)] == CONTROLS
    assert [i["case"] for i in json.loads(outputs)["cases"]] == CONTROLS


def read_json(name):
    return json.loads((DATA / name).read_bytes())


def knapsacks():
    numbers = iter((DATA / "mknap1.txt").read_text("ascii").split())
    assert int(next(numbers)) == 7
    instances = {}
    for i in range(1, 8):
        n, m, optimum = int(next(numbers)), int(next(numbers)), next(numbers)
        profits = [next(numbers) for _ in range(n)]
        matrix = [[int(next(numbers)) for _ in range(n)] for _ in range(m)]
        limits = [int(next(numbers)) for _ in range(m)]
        instances[f"mknap1-{i}"] = profits, matrix, limits, optimum
    assert next(numbers, None) is None
    return instances


def check_knapsack(name, proof, draft, ref):
    profits, matrix, limits, official = knapsacks()[name]
    names = [f"x{i+1}" for i in range(len(profits))]

    def expression(values):
        return " + ".join(f"{c}{x}" for c, x in zip(values, names, strict=True) if Fraction(c))

    rows = [f"{expression(row)} <= {b}" for row, b in zip(matrix, limits, strict=True)]
    rows.extend(f"{x} <= 1" for x in names)
    assert draft == dict(kind="integer", variables=names, sense="maximize",
                         objective=expression(profits), constraints=rows)
    # Raw source rows, not the workbench's compiled model or its bound tightening.
    feasible = 0
    choices = []
    weights = list(map(Fraction, profits))
    for point in product((0, 1), repeat=len(names)):
        selected = [j for j, bit in enumerate(point) if bit]
        if any(sum(row[j] for j in selected) > b for row, b in zip(matrix, limits, strict=True)):
            continue
        feasible += 1
        value = sum(weights[j] for j in selected)
        assert value <= Fraction(official)
        if value == Fraction(official):
            choices.append([j+1 for j in selected])
    assert ref["binary_vectors"] == 2**len(names)
    assert choices == ref["optimal_items"]
    assert proof["feasible_count"] == feasible == ref["feasible"]
    assert proof["optimal_count"] == len(choices) > 0
    assert Fraction(proof["objective"]) == Fraction(official) == Fraction(ref["official"])
    decisions = proof["decisions"]
    assert set(decisions) == set(names) and set(decisions.values()) <= {0, 1}
    assert [j for j, x in enumerate(names, 1) if decisions[x]] in choices


def check_line(name, proof, draft, ref):
    x, y = ref["x"], ref["y"]
    assert draft == dict(kind="regression", filename=name + ".csv", sheet="", x=x, y=y)
    with (DATA / "inputs" / draft["filename"]).open(encoding="utf-8", newline="") as f:
        pairs = [(Fraction(row[x]), Fraction(row[y])) for row in csv.DictReader(f)]
    assert proof["observations"] == len(pairs) == ref["n"]
    # Pairwise differences give a reference independent of the runtime's normal equations.
    xx = xy = 0
    for (a, b), (c, d) in combinations(pairs, 2):
        xx += (a - c)**2
        xy += (a - c) * (b - d)
    slope = xy / xx
    intercept = sum(b - slope * a for a, b in pairs) / len(pairs)
    sse = sum((b - intercept - slope * a)**2 for a, b in pairs)
    assert proof["coefficients"] == {key: ref[key] for key in ("intercept", "slope")}
    assert ref["intercept"] == str(intercept) and ref["slope"] == str(slope)
    assert proof["normal_equations"]["sse"] == ref["sse"] == str(sse)


@pytest.fixture
def offline_client(client, account, monkeypatch):
    def deny(*args, **kwargs):
        pytest.fail("confirmed workflow attempted to create a model client")

    monkeypatch.setattr(workflow, "LLM", deny)
    yield client
    assert not account


def check_result_review(api, tid, original_plan):
    """Simulate the second decision only after independent checks of the downloaded archive."""
    from test_result_review import decide, delivery

    result = delivery(api, tid)
    assert result["plan"] == original_plan and original_plan["origin"] == "local"
    review = result["result_review"]
    assert review["status"] == "pending"
    assert review["facts"]["answer"] == result["answers"][0]
    assert all(review["facts"].values())
    assert api.get(url(tid) + "/review.md").status_code == 409
    assert decide(api, tid, review, feedback="自动化测试模拟复核").status_code == 200
    receipt = api.get(url(tid) + "/review.md")
    assert receipt.status_code == 200 and "自动化测试模拟复核" in receipt.text
    assert review["facts"]["answer"] in receipt.text


@pytest.fixture(params=[False, True], ids=["v2", "v3"])
def planned(request):
    return request.param


def approve(api, tid, state, planned):
    if not planned:
        return confirm(api, tid, state)
    from test_review_plan import consent

    assert not state["confirmed"]
    if state["plan"]["ready"]:
        assert state["plan"]["draft"] == state["draft"]
    else:
        assert state["plan"]["reason"]
    return consent(api, tid, state)


def download(client, tid, target):
    terminal = run_task(client, tid)["data"]
    assert terminal["status"] == "completed", terminal.get("error_message")
    delivery = client.get(url(tid) + "/delivery").json()
    assert delivery["answers"] and not delivery["confirmation"]["edited"]
    response = client.get(url(tid) + "/workspace.zip")
    assert response.status_code == 200, response.text[:120]
    target.write_bytes(response.content)
    digest = response.headers["X-Workspace-SHA256"]
    receipt = verify_workspace(target, expected_sha256=digest)
    assert receipt["passed"] and receipt["external_digest_checked"], receipt
    assert receipt["confirmed_model"]["proposal_origin"] == "local"
    assert not receipt["confirmed_model"]["edited"]
    with ZipFile(target) as z:
        assert z.read("guidance.md") == client.get(url(tid) + "/guidance.md").content
    return receipt


@pytest.mark.parametrize("name", PUBLIC)
def test_complete_public_selection(offline_client, name, tmp_path, planned):
    api = offline_client
    refs = read_json("sources.json")
    ref = refs["references"][name]
    question = DATA / "inputs" / (name + ".txt")
    tid = create(api, "", expect_files=True, **({"review_requests": 4} if planned else {}))
    sent = api.post(url(tid) + "/upload", data={"purpose": "question_source"},
                    files={"file": (question.name, question.read_bytes())})
    assert sent.status_code == 200, sent.text
    if name in REGRESSIONS:
        csv_file = question.with_suffix(".csv")
        assert upload(api, tid, csv_file.name, csv_file.read_bytes()).status_code == 200
    state = sheet(api, tid)
    assert state["origin"] == "local" and state["draft"] == state["suggestion"]
    result = approve(api, tid, state, planned)
    if name in OVER_LIMIT:
        if planned:
            assert not state["plan"]["ready"]
            if ref["items"] > 30:
                assert state["plan"]["draft"] is None
        record = read_json("receipts.json")["over_limit"][name]
        assert result.status_code == record["http_status"] == 400, result.text
        assert not record["published"] and record["stage"] == "confirmation"
        if ref["items"] > 30:
            assert "超出编辑容量" in str(state["review_notes"])
        else:
            assert "候选点" in result.text
        task = api.get(url(tid)).json()
        assert not sheet(api, tid)["confirmed"] and not task["auto_started"]
        assert task["status"] == record["task_status"] == "pending"
        assert api.get(url(tid) + "/guidance.md").status_code == 404
        assert api.get(url(tid) + "/workspace.zip").status_code == 409
        return
    assert result.status_code == 200, result.text
    target = tmp_path / (name + ".zip")
    receipt = download(api, tid, target)
    proof, = receipt["calculations"]
    with ZipFile(target) as z:
        assert z.read("inputs/question/" + question.name) == question.read_bytes()
        if name in REGRESSIONS:
            assert z.read("data/" + csv_file.name) == csv_file.read_bytes()
    if name in REGRESSIONS:
        check_line(name, proof, state["draft"], ref)
    else:
        check_knapsack(name, proof, state["draft"], ref)
    if planned:
        check_result_review(api, tid, state["plan"])


@pytest.mark.parametrize("case", CONTROLS)
def test_frozen_control_through_http_ws_and_download(offline_client, tmp_path, case, planned):
    index = CONTROLS.index(case)
    expected = read_json("controls.json")[index]
    previous = read_json("controls-receipt.json")["cases"][index]
    assert expected["case"] == case == previous["case"]
    api = offline_client
    tid = create(api, expected["text"], **({"review_requests": 4} if planned else {}))
    if "csv" in expected:
        assert upload(api, tid, "sample.csv", expected["csv"].encode()).status_code == 200
    state = sheet(api, tid)
    assert state["origin"] == "local" and state["draft"] == state["suggestion"]
    approved = approve(api, tid, state, planned)
    assert approved.status_code == 200, approved.text
    receipt = download(api, tid, tmp_path / "actual.zip")
    proof, = receipt["calculations"]
    assert previous["passed"] and previous["status"] == receipt["task_status"] == "completed"
    assert receipt["files_checked"] == previous["files"]
    if "csv" in expected:
        assert [state["draft"][k] for k in ("x", "y")] == [expected["x"], expected["y"]]
        assert proof["coefficients"] == expected["exact"] and proof["observations"] == expected["n"]
        assert proof["normal_equations"] == previous["proof"]["normal_equations"]
    else:
        assert proof["objective"] == expected["objective"]
        assert set(proof["decisions"]) == set(expected["variables"])
        assert [proof["decisions"][v] for v in expected["variables"]] in expected["choices"]
        assert proof["feasible_count"] == expected["feasible"]
        assert proof["optimal_count"] == len(expected["choices"])
    if planned:
        check_result_review(api, tid, state["plan"])


@pytest.mark.parametrize("name", ["cp_sat", "cars"])
def test_v3_public_samples_with_original_files(offline_client, tmp_path, name):
    from scripts.check_public_case import verify_public_archive
    from test_model_sheet import SAMPLES

    api = offline_client
    source = SAMPLES / name
    tid = create(api, "", expect_files=True, review_requests=4)
    incoming = api.post(url(tid) + "/upload", data={"purpose": "question_source"},
                        files={"file": ("question.txt", (source / "question.txt").read_bytes())})
    assert incoming.status_code == 200
    if name == "cars":
        assert upload(api, tid, "cars.csv", (source / "cars.csv").read_bytes()).status_code == 200
    state = sheet(api, tid)
    approved = approve(api, tid, state, True)
    assert approved.status_code == 200, approved.text
    target = tmp_path / (name + ".zip")
    digest = download(api, tid, target)["archive_sha256"]
    receipt = verify_public_archive(name, target, expected_sha256=digest)
    assert receipt["passed"] and receipt["external_digest_checked"], receipt
    if name == "cars":
        assert receipt["independent"]["sse"] == "194429048/17125"
    else:
        assert receipt["independent"]["optimal_points"] == [[7, 3, 5]]
    check_result_review(api, tid, state["plan"])


@pytest.mark.parametrize("name", DOWNLOADS)
def test_preserved_download_matches_its_original_evidence(name):
    from scripts.check_public_case import verify_public_archive

    archive = DATA / "workspaces" / (name + ".zip")
    record = read_json("receipts.json")["downloads"][name]
    digest = record["archive_sha256"]
    if name in ("cp_sat", "cars"):
        result = verify_public_archive(name, archive, expected_sha256=digest)
    else:
        result = verify_workspace(archive, expected_sha256=digest)
    assert result["passed"] and result["external_digest_checked"], result
    for field in ("task_id", "guidance_sha256", "files_checked", "archive_sha256"):
        assert result[field] == record[field]
    assert result["confirmed_model"]["proposal_origin"] == "local"
    assert result["confirmed_model"]["edited"] == record["edited"] == (name == "revised")
    proof, = result["calculations"]
    if "objective" in proof:
        for field in ("objective", "decisions", "feasible_count", "optimal_count"):
            assert proof[field] == record[field]
    else:
        assert proof["observations"] == record["observations"]
        assert proof["coefficients"] == record["coefficients"]
        assert proof["normal_equations"]["sse"] == record["sse"]
    if name in ("original", "revised"):
        assert proof["objective"] == ("23" if name == "original" else "22")
    if name in PUBLIC:
        ref = read_json("sources.json")["references"][name]
        with ZipFile(archive) as z:
            draft = json.loads(z.read("inputs/confirmed/decision.json"))["draft"]
            assert z.read(f"inputs/question/{name}.txt") == (DATA / "inputs" / f"{name}.txt").read_bytes()
            if name in REGRESSIONS:
                assert z.read(f"data/{name}.csv") == (DATA / "inputs" / f"{name}.csv").read_bytes()
                check_line(name, proof, draft, ref)
            else:
                check_knapsack(name, proof, draft, ref)
