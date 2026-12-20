"""Offline checks of the single authorized trial and a seeded family of directed graphs."""
import csv
from decimal import Decimal
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from random import Random
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from app.guidance.model_sheet import review_draft
from app.guidance.operator_runtimes.graph import shortest_path_max_flow
from scripts.verify_workspace import verify_workspace
from test_reviewed_route import QUESTION, ROUTE, route_task


SAMPLE = Path(__file__).parent / "fixtures" / "reviewed_route"
ARCHIVE = SAMPLE / "trial.zip"
SHA = "7f4a35562ddad2446504b9c2bc6d3627588f5c890fc06ed53932cccd1976f177"


def all_paths(text, column):
    """Independent reference. Use literal row numbers and decimals, including parallel arcs."""
    edges = list(enumerate(csv.DictReader(StringIO(text)), 2))

    def walk(nodes, rows, value):
        if nodes[-1] == "D":
            yield value, nodes, rows
            return
        for number, edge in edges:
            target = edge["终点"]
            if edge["起点"] == nodes[-1] and target not in nodes:
                yield from walk(nodes + [target], rows + [number], value + Decimal(edge[column]))

    return sorted(walk(["A"], [], Decimal(0)))


def test_one_trial_reopens_with_original_inputs_and_separate_human_review():
    ledger = json.loads((SAMPLE / "receipt.json").read_bytes())
    result = verify_workspace(ARCHIVE, expected_sha256=SHA)
    assert result["passed"] and result["external_digest_checked"], result
    assert result["archive_sha256"] == ledger["archive_sha256"] == SHA
    assert result["task_id"] == ledger["task_id"]
    assert result["confirmed_model"]["proposal_origin"] == "ai"
    with ZipFile(ARCHIVE) as z:
        raw = z.read("data/roads.csv")
        assert raw == (SAMPLE / "roads.csv").read_bytes()
        assert "review.md" not in z.namelist()
        decision = json.loads(z.read("inputs/confirmed/decision.json"))
    assert decision["question"] == QUESTION
    assert decision["plan"]["draft"] == dict(ROUTE, weight="距离", unit="公里")
    assert decision["resolutions"][0]["action"] == "exclude"
    assert all_paths(raw.decode(), "时间")[0] == (4, ["A", "B", "D"], [2, 3])
    best = all_paths(raw.decode(), "距离")[0]
    proof, = result["calculations"]
    assert (proof["distance"], proof["path"], proof["edge_rows"]) == best == (3, ["A", "C", "D"], [4, 5])
    assert proof["unit"] == "公里"
    assert ledger["human_review_at_capture"] == "pending" and not ledger["blind_trial"]
    calls = ledger["calls"]
    assert [c["response_accepted"] for c in calls] == [True, True, False, True]
    assert sum(c["total_tokens"] for c in calls) == ledger["known_tokens"] == 8250
    assert Decimal(ledger["conservative_cny"]) == Decimal(8250) * 8 / 1_000_000


def test_trial_changed_cell_rejected_even_if_external_checksum_is_recomputed(tmp_path):
    target = tmp_path / "changed.zip"
    with ZipFile(ARCHIVE) as original, ZipFile(target, "w", ZIP_DEFLATED) as changed:
        for name in original.namelist():
            content = original.read(name)
            if name == "data/roads.csv":
                assert b"A,C,4,1,10" in content
                content = content.replace(b"A,C,4,1,10", b"A,C,4,9,10")
            changed.writestr(name, content)
    external = verify_workspace(target, expected_sha256=SHA)
    assert not external["passed"] and "external digest" in external["reason"]
    internal = verify_workspace(target, expected_sha256=sha256(target.read_bytes()).hexdigest())
    assert internal["external_digest_checked"] and not internal["passed"]
    assert "mismatch: data/roads.csv" in internal["reason"]


@pytest.mark.parametrize("seed", range(100))
def test_nonnegative_graph_against_exhaustive_original_row_paths(seed, tmp_path):
    rng = Random(seed)
    labels = list("ABCDEF")
    arcs = [("A", "B"), ("B", "A"), ("B", "D"), ("A", "D"), ("A", "D")]
    arcs.extend(rng.sample(labels, 2) for _ in range(10))
    rows = ["起点,终点,时间,容量"]
    for source, target in arcs:
        cost = Decimal(rng.choice([0, 0, 1, 2, 3, 7, 11, 15, 30, 105])) / 10
        rows.append(f"{source},{target},{cost},{rng.randrange(0, 20)}")
    table = "\n".join(rows) + "\n"
    route_task(tmp_path, table)
    model = review_draft(tmp_path, ROUTE)
    computed = shortest_path_max_flow(inputs={"metrics": model.metrics}, parameters=model.operators()[1]["parameters"],
                                      work_dir=tmp_path, random_seed=None)
    checked = model.verify(computed["analysis"])
    paths = all_paths(table, "时间")
    actual = (Decimal(str(checked["total"])), checked["path"], [leg["row"] for leg in checked["legs"]])
    assert actual in paths and actual[0] == paths[0][0]
