"""Review an original directed edge list before mapping it into the registered graph tool."""
from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Literal

from openpyxl import load_workbook
from pydantic import BaseModel, ConfigDict, Field


class RouteDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_max_length=100)

    kind: Literal["route"]
    filename: str = Field(max_length=255)
    sheet: str = Field(max_length=64)
    tail: str
    head: str
    weight: str
    capacity: str
    start: str
    end: str
    unit: str = Field(max_length=16)


def route_hint(question, tables):
    """Only propose explicit endpoints and a recognizable metric. Leave ambiguous fields empty."""
    table = tables[0] if len(tables) == 1 else {}

    def column(pattern):
        options = [name for name in table.get("columns", []) if re.fullmatch(pattern, name, re.I)]
        return options[0] if len(options) == 1 else ""

    terminals = re.search(r"(?:从|由|from)\s*([\w.-]+?)\s*(?:到|至|→|\bto\b)\s*([\w.-]+)", question, re.I)
    start, end = terminals.groups() if terminals else ("", "")
    end = re.split("的|求|找|选|走|最|共|应|需", end)[0]
    time = re.search(r"时间|耗时|分钟|最快|time|fastest", question, re.I)
    length = re.search(r"距离|路程|公里|里程|distance|length", question, re.I)
    metric, unit = "", ""
    if time and not length:
        metric = column(r"(?:时间|耗时|通行时间|time|minutes?)(?:[（(].+[）)])?")
        unit = next((u for u in ("分钟", "小时", "秒") if u in question + metric), "")
    elif length and not time:
        metric = column(r"(?:距离|路程|里程|长度|distance|length)(?:[（(].+[）)])?")
        unit = next((u for u in ("公里", "千米", "米") if u in question + metric), "")
    return RouteDraft(
        kind="route", filename=table.get("filename", ""), sheet=table.get("sheet", ""),
        tail=column(r"起点|始点|出发地|from|source|tail"), head=column(r"终点|目的地|to|target|head"),
        weight=metric, capacity=column(r"容量|通行能力|capacity"), start=start, end=end, unit=unit,
    ).model_dump()


def route_summary(draft):
    return (f"{draft['start']} → {draft['end']}，最小化 {draft['weight']}（{draft['unit']}），"
            f"按 {draft['tail']} → {draft['head']} 读取全部有向边，容量列 {draft['capacity']}")


def _rows(path, page):
    if path.suffix.lower() == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as stream:
            yield from csv.reader(stream, strict=True)
        return
    book = load_workbook(path, read_only=True, data_only=False)
    try:
        yield from book[page].iter_rows(values_only=True)
    finally:
        book.close()


def _metric(value):
    if not re.fullmatch(r"\d{1,10}(?:\.\d{1,6})?", str(value)):
        raise ValueError("权重和容量必须是非负数，最多十位整数、六位小数，不能有空行、公式或缺值。")
    parsed = float(value)
    if Decimal(str(parsed)) != Decimal(str(value)):
        raise ValueError("原始数值超出本地算子的精度，请先统一量级或减少小数位。")
    return parsed


_UNITS = {
    "秒": ("秒", "s", "sec", "second", "seconds"),
    "分钟": ("分钟", "分", "min", "minute", "minutes"),
    "小时": ("小时", "时", "h", "hour", "hours"),
    "米": ("米", "m", "meter", "meters", "metre", "metres"),
    "公里": ("公里", "千米", "km", "kilometer", "kilometers", "kilometre", "kilometres"),
}


def _unit(text):
    return next((name for name, aliases in _UNITS.items() if text.casefold() in aliases), "")


def _check_units(weight, unit):
    """The operator sums original values. Selecting a different display unit cannot convert them."""
    suffix = re.search(r"[（(]\s*([^()（）]+?)\s*[）)]$", weight)
    declared = _unit(suffix[1]) if suffix else _unit(weight)
    selected = _unit(unit)
    name = weight[:suffix.start()].strip() if suffix else weight
    is_time = re.fullmatch(r"时间|耗时|通行时间|time|minutes?", name, re.I)
    is_length = re.fullmatch(r"距离|路程|里程|长度|distance|length", name, re.I)
    if (declared and declared != selected or is_time and selected in {"米", "公里"}
            or is_length and selected in {"秒", "分钟", "小时"}):
        raise ValueError("权重单位与原始列不符。本次只累加原值，不换算单位。")


@dataclass(frozen=True)
class RouteSheet:
    draft: RouteDraft
    labels: list[str]
    endpoints: list[list[int]]
    metrics: list[list[float]]

    @property
    def source(self):
        return "data/" + self.draft.filename

    @property
    def facts(self):
        return [("network", len(self.endpoints)), ("terminals", "有向起终点"), ("metric", "最小累计权重")]

    @property
    def conditions(self):
        d = self.draft
        table = f"工作表 “{d.sheet}”。" if d.sheet else ""
        return (f"附件 “{d.filename}”。{table}第一行为表头，按 “{d.tail}” 到 “{d.head}” 读取全部 {len(self.endpoints)} 条有向边。\n"
                f"从 “{d.start}” 到 “{d.end}” 求一条最短路。节点按首次出现顺序从零编号，顺序为 {'、'.join(self.labels)}。\n"
                f"最小化 “{d.weight}” 之和，单位为 “{d.unit}”。“{d.capacity}” 只用于流量核验，不限制路径。\n")

    def operators(self):
        d = self.draft
        return [
            {"node_id": "read", "operator_id": "data.read_excel_table", "inputs": {"source": self.source},
             "outputs": ["table"], "source_fact_ids": ["network"],
             "parameters": {"sheet": d.sheet or 0, "columns": [d.weight, d.capacity],
                            "rename": {d.weight: "cost", d.capacity: "capacity"},
                            "matrix_columns": ["cost", "capacity"], "matrix_name": "metrics"}},
            {"node_id": "route", "operator_id": "graph.shortest_path_max_flow",
             "inputs": {"metrics": "table.metrics"}, "outputs": ["network_result"],
             "source_fact_ids": ["terminals", "metric"],
             "parameters": {"node_count": len(self.labels), "source": self.labels.index(d.start),
                            "sink": self.labels.index(d.end), "endpoints": self.endpoints}},
        ]

    def check_model(self, component, answer):
        if component.kind != "operator_graph" or answer.value_ref != "network_result" or len(component.operators) != 2:
            raise ValueError("必须保留确认的读表和最短路计算。")
        for actual, expected in zip(component.operators, self.operators(), strict=True):
            if any(getattr(actual, key) != expected[key] for key in ("node_id", "operator_id", "inputs", "outputs", "parameters")):
                raise ValueError("路网、端点或权重与确认方案不符。")
        return {"network": "operators/0", "terminals": "operators/1", "metric": "operators/1",
                "$objective": "operators/1", "$formulation": "operators"}

    def verify(self, result):
        """Bind every edge, even unused ones. Recalculate the optimum with exact decimal weights."""
        args = self.operators()[1]["parameters"]
        if any(result.get(k) != args[k] for k in ("source", "sink", "node_count")):
            raise ValueError("计算起终点与确认记录不符。")
        expected = [dict(id=i, source=a, target=b, weight=w, capacity=c)
                    for i, ((a, b), (w, c)) in enumerate(zip(self.endpoints, self.metrics, strict=True))]
        if result.get("edges") != expected:
            raise ValueError("计算使用的边或权重与原始表格不一致。")
        best = [Decimal("Infinity")] * len(self.labels)
        best[args["source"]] = Decimal(0)
        for _ in range(len(self.labels) - 1):
            changed = False
            for (a, b), (weight, _) in zip(self.endpoints, self.metrics, strict=True):
                candidate = best[a] + Decimal(str(weight))
                if candidate < best[b]:
                    best[b] = candidate
                    changed = True
            if not changed:
                break
        route = result["shortest_path"]
        path = route["path"]
        ids = route["edge_ids"]
        if (not path or path[0] != args["source"] or path[-1] != args["sink"]
                or len(path) != len(ids) + 1 or len(set(path)) != len(path)):
            raise ValueError("未找到可核对的起终点路径，请核对方向和可达性。")
        legs = []
        for a, b, i in zip(path[:-1], path[1:], ids, strict=True):
            if type(i) is not int or not 0 <= i < len(expected) or self.endpoints[i] != [a, b]:
                raise ValueError("路径与原始表格的方向不符。")
            legs.append({"from": self.labels[a], "to": self.labels[b], "row": i + 2, "weight": self.metrics[i][0]})
        exact = sum(Decimal(str(leg["weight"])) for leg in legs)
        if (exact != best[args["sink"]] or not isinstance(route["distance"], (int, float))
                or abs(Decimal(str(route["distance"])) - exact) > Decimal("0.0000005")):
            raise ValueError("最短路总权重未通过原表复算。")
        return dict(path=[self.labels[i] for i in path], total=float(exact), unit=self.draft.unit,
                    weight=self.draft.weight, filename=self.draft.filename, sheet=self.draft.sheet, legs=legs)


def review_route(root: Path, draft: RouteDraft, table: dict) -> RouteSheet:
    columns = [draft.tail, draft.head, draft.weight, draft.capacity]
    if len(set(columns)) != 4 or not set(columns) <= set(table["columns"]):
        raise ValueError("请为起点、终点、权重和容量各选一个不同的原始列。")
    if not re.fullmatch(r"[\w./%·元]+", draft.unit) or any(re.search(r'[\r\n"“”|\x60]', v)
            for v in (draft.filename, draft.sheet, *columns)):
        raise ValueError("请明确权重单位，并核对文件名和列名。")
    _check_units(draft.weight, draft.unit)
    if not 2 <= table["count"] <= 200:
        raise ValueError("实验版路网支持 2 至 200 条有向边。")
    labels, edges, metrics = [], [], []
    rows = _rows(root / "data" / draft.filename, draft.sheet)
    try:
        header = next(rows)
        positions = [header.index(k) for k in columns]
        for row in rows:
            if len(metrics) == table["count"]:
                if any(cell not in (None, "") for cell in row):
                    raise ValueError("路网表实际范围已变化。")
                continue
            u, v, weight, capacity = (row[i] if i < len(row) else None for i in positions)
            if any(x is None or not re.fullmatch(r"[\w.-]{1,32}", str(x)) for x in (u, v)) or u == v:
                raise ValueError("节点名称限文字、数字、点、横线和下划线，不能缺失或形成自环。")
            for label in (str(u), str(v)):
                if label not in labels:
                    labels.append(label)
            edges.append([labels.index(str(u)), labels.index(str(v))])
            metrics.append([_metric(weight), _metric(capacity)])
    finally:
        rows.close()
    if len(metrics) != table["count"] or draft.start == draft.end or not {draft.start, draft.end} <= set(labels):
        raise ValueError("请核对路网原表，以及两个不同的起点和终点名称。")
    return RouteSheet(draft, labels, edges, metrics)
