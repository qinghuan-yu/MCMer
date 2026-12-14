"""Frozen public tasks. Only model submissions are replayed, never computed answers."""
from __future__ import annotations

from collections import defaultdict, deque
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path

from app.services.source_ingest import ingest_question_source

ROOT = Path(__file__).with_name("examples") / "public_cases"
# These receipts bind the case, original inputs, recorded actions and original blocked outcome.
RECEIPTS = {
    "pails": "8e3fb4b355c5ddec64925953ccdee62ab9d4d9235e98700d3548c7f9544d1398",
    "norris": "e70ea720c5f098ba29f2cc90752a767a9205f0962a0e5ae03eacd2df25625dcb",
    "cutting": "4a7a1ce7ccd1c34c2772463db87067a4311d2ff51633d8e009e3fbd6a4af9de2",
}


def _read_checked(path: Path, digest: str) -> bytes:
    data = path.read_bytes()
    if sha256(data).hexdigest() != digest:
        raise ValueError(f"公开示例文件校验失败（{path.name}）。")
    return data


@dataclass(frozen=True)
class PublicCase:
    name: str
    receipt: dict
    case: dict
    originals: dict[str, bytes]
    actions: list[dict]

    @classmethod
    def load(cls, name: str) -> PublicCase:
        if name not in RECEIPTS:
            raise ValueError("未知的公开示例。")
        folder = ROOT / name
        receipt = json.loads(_read_checked(folder / "live_receipt.json", RECEIPTS[name]))
        case = json.loads(_read_checked(folder / "case.json", receipt["case_sha256"]))
        actions = json.loads(_read_checked(folder / "actions.json", receipt["actions_sha256"]))
        if (receipt["case_id"] != name or case["case_id"] != name or receipt["publication"] != "blocked"
                or receipt["summary"]["calls_total"] != len(actions)):
            raise ValueError("公开示例与原始回执不符。")
        originals = {"inputs/question/question.txt": _read_checked(folder / case["task_file"], case["task_sha256"])}
        for attachment in case["attachments"]:
            originals["data/" + attachment["file"]] = _read_checked(folder / attachment["file"], attachment["sha256"])
        return cls(name, receipt, case, originals, actions)

    @property
    def note(self) -> dict:
        repair = self.name == "cutting"
        text = ("离线修复示例。原实测在建模阶段阻断。脚本整理原算子草稿并模拟审核，本次重新求解和复核。"
                if repair else "离线回放原模型动作。原实测在报告审核阶段阻断，本次重新求解和复核。")
        return {
            "offline_example": self.name,
            "example_mode": "scripted_repair" if repair else "recorded_actions",
            "example_note": text + "本次无外部模型调用。",
            "live_status": self.receipt["publication"],
            "live_receipt_sha256": RECEIPTS[self.name],
            "source_url": self.case["source_url"],
        }

    def install(self, task: dict) -> dict:
        root = Path(task["work_dir"])
        for name, data in self.originals.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as stream:
                stream.write(data)
        source = root / "inputs/question/question.txt"
        updates = ingest_question_source(str(source), task)
        updates["question"] = updates["source_question"] = updates["source_question_text"]
        return updates

    def check_originals(self, root: Path) -> None:
        files = {p.relative_to(root).as_posix() for folder in ("inputs", "data") for p in (root / folder).rglob("*")
                 if p.is_file() or p.is_symlink()}
        if (files != set(self.originals) or any((root / name).is_symlink() or (root / name).read_bytes() != data
                                               for name, data in self.originals.items())):
            raise ValueError("原件与所选公开题不一致，已停止离线回放。")

    def check_task(self, task: dict) -> None:
        root = Path(task["work_dir"])
        self.check_originals(root)
        source = self.originals["inputs/question/question.txt"].decode("utf-8").strip()
        if any(task.get(key) != source for key in ("question", "source_question", "source_question_text")):
            raise ValueError("任务内容或回放声明与所选公开题不一致。")


def _cutting_completion(turns: list[dict]) -> list[dict]:
    """An explicit tutorial continuation. No submit_model or reviewer reply exists in the live run."""
    parameters = turns[-2]["actions"][0][1]["parameters"]
    edit = deepcopy(turns[-1]["actions"][0][1])
    sub, = edit["architecture"]["subproblems"]
    operator, = sub["operators"]
    if operator["operator_id"] != "optimization.cuboid_cut_sequence":
        raise ValueError("原切割算子已变化。")
    edit["remove"] = [{"section": "parameters", "id": p["id"]} for p in parameters]
    # Keep the model's geometry, costs, scenarios, source facts and solver invocation exactly.
    # Avoid claiming unexecuted alternative scenarios or publishing one whole solution nine times.
    sub["objective"] = "固定底面，求全部情景的最小加工费用与切序，比较贪心与零换向费准则。"
    sub["assumptions"] = []
    sub["data"] = [row for row in sub["data"] if row["id"] != "d_counting_convention"]
    sub["candidate_models"] = [
        {"id": name, "role": role, "selection_metric": "total_cost",
         "operator_node_ids": [operator["node_id"]], "applicability_boundary": "固定底面，六面各切一次。"}
        for name, role in (("immediate_cost", "baseline"), ("subset_dp", "recommended"))
    ]
    sub["validation"] = {"model_families": ["cuboid_cutting"], "identifiability_checks": ["各面移除厚度为正"],
                         "evidence_checks": ["逐切序核对面积费用和换向次数"], "robustness_checks": ["交点和并列切序"]}
    sub["final_answers"] = [{
        "id": "solution", "item": "切序总数、费用模型、全部最优切序及准则评价",
        "value_ref": operator["outputs"][0], "status": "evidence_verified", "evidence_ids": [operator["node_id"]],
    }]
    return [{"agent": "GuidanceModeler", "actions": [("edit_model", edit), ("submit_model", {})]},
            {"agent": "GuidanceModelReviewer_problem1", "example_review": operator}]


def _tutorial_review(operator, context):
    part = context["subproblem_model"]
    component, = part["execution_components"]
    node, = component["operators"]
    if (part["subproblem_id"] != "problem1" or part["assumptions"]
            or any(node[key] != operator[key] for key in ("node_id", "operator_id", "parameters", "source_fact_ids"))
            or set(context["mathematical_requirements"]) != {*node["source_fact_ids"], "$objective", "$formulation"}):
        raise ValueError("离线示例只接受已登记的切割模型。")
    return {"subproblem_id": "problem1", "status": "approved", "mathematical_checks": [
        {"requirement_id": key, "status": "passed", "model_paths": ["/execution_components/0/operators/0"],
         "rationale": "离线示例模拟审核。后续从原题核对尺寸、计费规则及场景，再以全排列复核实际输出。"}
        for key in context["mathematical_requirements"]]}


class PublicReplies:
    """Per-pipeline replay transport. Each agent has an exact, finite transcript."""

    def __init__(self, example: PublicCase, **settings):
        self.__dict__.update(settings)
        self.model = "offline/" + example.name
        self.turns = defaultdict(deque)
        turns = list(example.actions)
        if example.name == "cutting":
            turns.extend(_cutting_completion(example.actions))
        for turn in turns:
            self.turns[turn["agent"]].append(turn)

    async def chat(self, *, agent_name, history, **kwargs):
        from litellm import ModelResponse
        if not self.turns[agent_name]:
            raise ValueError(f"离线回放没有该阶段的后续动作（{agent_name}）。")
        turn = self.turns[agent_name].popleft()
        if bool(kwargs.get("tools")) != ("actions" in turn):
            raise ValueError("离线回放的建模工具合同已变化。")
        if "actions" in turn:
            calls = [{"id": f"call_{len(history)}_{i}", "type": "function",
                      "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}
                     for i, (name, args) in enumerate(turn["actions"])]
            return ModelResponse(choices=[{"finish_reason": "tool_calls",
                                           "message": {"role": "assistant", "tool_calls": calls}}])
        reply = (_tutorial_review(turn["example_review"], json.loads(history[1]["content"]))
                 if "example_review" in turn else turn["submission"])
        return ModelResponse(choices=[{"finish_reason": "stop", "message": {
            "role": "assistant", "content": reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False),
        }}])
