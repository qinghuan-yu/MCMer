"""Cross-check explicit single-problem linear statements. Never evaluate source text."""
from __future__ import annotations

from fractions import Fraction
from math import floor, gcd, lcm
import re
import unicodedata

from app.guidance.model_validation.integer_proof import EnumerationLimit, enumerate_optimum
from app.guidance.provenance import SourceConfirmationRequired, question_for_validation


_NAME = r"[A-Za-z_][A-Za-z_0-9]*"
_DECIMAL = r"(?:\d+(?:\.\d+)?|\.\d+)"
_TERM = re.compile(rf"([+-]?)\s*(?:({_DECIMAL})\s*\*?\s*)?({_NAME})")
_OBJECTIVE = re.compile(
    r"(?:(?:目标(?:是|为)?\s*[:：]?\s*)?(最大化|最小化|maximize|minimize|max|min)\s*:?\s*(.+)"
    r"|使\s*(.+?)\s*尽可能(大|小))", re.I,
)
_BOUND = re.compile(
    rf"(?:(?:可行解须同时|须同时|同时|必须|须|另需)?满足\s*|(?:第.+?条)?约束\s*:\s*|subject to\s+)?"
    rf"(.+?)\s*(<=|>=|=)\s*([+-]?{_DECIMAL})", re.I,
)
_SEPARATOR = r"(?:[,、](?:\s*and\b)?|和|与|及|\band\b)"
_DOMAIN = re.compile(
    rf"(?<![A-Za-z_0-9])(?P<names>{_NAME}(?:\s*{_SEPARATOR}\s*{_NAME})*)\s*"
    r"(?:(?:均|都|只能)?(?:为|是|取)\s*非负整数"
    r"|\b(?:are|is|be|must\s+be)\s+non[- ]?negative\s+integers?\b)", re.I,
)
_UPPER = re.compile(r"(?:不(?:能|得)?(?:超过|高于|大于)|至多|最多)(?:为)?"
                    r"|\b(?:(?:is\s+)?at most|cannot exceed|does not exceed)\b", re.I)
_LOWER = re.compile(r"(?:不(?:能|得)?(?:低于|少于|小于)|至少)(?:为)?"
                    r"|\b(?:(?:is\s+)?at least|cannot be less than)\b", re.I)
_MAPPING = re.compile(r"(?m)^[ \t]*变量映射\s*:\s*([^\n。]+)。?[ \t]*$")
_RESTRICTION = re.compile(
    r"[<>=≠]|最大化|最小化|尽可能[大小]|必须|不得|不能|只能|不允许|不少于|不低于|限制|上限|下限|偶数|奇数"
    r"|至多|至少|最多|换算|折合|另有约束|附加约束|额外约束|需满足|要求满足|且须|严格小于|严格大于"
    r"|大于|小于|高于|低于|不可|取值|取\s*[+-]?\d|以[^，,。；;\n]{1,10}计|倍数|互斥"
    r"|\b(?:minimize|maximize|must|subject to|less than|greater than|more than|cannot|limited to"
    r"|even|odd|multiples? of|either|exactly|strictly|at most|at least)\b", re.I,
)
_OPTIMA = r"(?:并列的?)?最优(?:整数)?(?:解|方案)"
_LIST_OPTIMA = re.compile(
    rf"(?:全部|所有|每一?个)(?:的)?\s*{_OPTIMA}|{_OPTIMA}(?:全部|都)列出"
    r"|\b(?:all|every)\s+optimal\s+solutions?\b", re.I,
)
_COUNT_OPTIMA = re.compile(
    rf"{_OPTIMA}(?:的|有|共有|是否|是不是)?(?:唯一|多少|几[种个]|数量|个数|总数)|唯一的?{_OPTIMA}"
    r"|(?:多少|几)[种个]最优|最优性与唯一性"
    r"|\b(?:number of|how many|unique)\s+optimal\s+solutions?\b|\boptimal solution (?:is )?unique\b", re.I,
)


def _check_requested_optima(text, compiled):
    listing = _LIST_OPTIMA.search(text)
    if not listing and not _COUNT_OPTIMA.search(text):
        return
    try:
        proof = enumerate_optimum(compiled)
    except EnumerationLimit as exc:
        raise SourceConfirmationRequired(
            "超出可完整枚举的范围，无法证明最优解的数量或唯一性。请提供能从原题验证的更紧边界。"
        ) from exc
    if listing and not proof.optimal_points:
        raise SourceConfirmationRequired(
            "题面要求列出全部最优解，超出报告可核对的清单容量。若允许只给出一个示例和总数，请在题面中明确。"
        )


def _source_axes(text, labels, domains):
    names = set().union(*domains)
    mappings = _MAPPING.findall(text)
    if not mappings and names == set(labels):
        return labels
    if len(mappings) == 1:
        fields = [re.fullmatch(rf"\s*({_NAME})\s*(?:->|→)\s*({_NAME})\s*", part)
                  for part in re.split("[、,]", mappings[0])]
        inverse = {m[2]: m[1] for m in fields if m}
        if (len(fields) == len(inverse) == len(names) and set(inverse) == set(labels)
                and set(inverse.values()) == names):
            return [inverse[label] for label in labels]
    raise SourceConfirmationRequired(
        f"原变量 {', '.join(sorted(names))} 与求解变量 {', '.join(labels)} 的对应关系不明确。"
        "请沿用原名，或单独一行写出完整的一一对应关系，如“变量映射：x -> a，y -> b”。")


def _linear(text, labels):
    """Only accept complete sums of signed, optionally scaled, named columns."""
    text = text.strip()
    coefficients = dict.fromkeys(labels, Fraction(0))
    position = 0
    while position < len(text):
        term = _TERM.match(text, position)
        if not term:
            return None
        sign, scale, variable = term.groups()
        if (position and not sign) or variable not in coefficients:
            return None
        coefficients[variable] += (-1 if sign == "-" else 1) * Fraction(scale or "1")
        position = term.end()
        while position < len(text) and text[position].isspace():
            position += 1
    return tuple(coefficients.values()) if any(coefficients.values()) else None


def _normalized(row, bound, sign, integer):
    """Primitive directed normal; an integer dot product may use a floored RHS."""
    coefficients = [sign * Fraction(str(value)) for value in row]
    scale = lcm(*(value.denominator for value in coefficients))
    scaled = tuple(int(value * scale) for value in coefficients)
    divisor = gcd(*scaled) or 1
    rhs = sign * Fraction(str(bound)) * scale / divisor
    return tuple(value // divisor for value in scaled), floor(rhs) if integer else rhs


def _compiled_bounds(compiled, integer):
    labels = compiled["variable_labels"]
    axes = [[int(i == j) for i in range(len(labels))] for j in range(len(labels))]
    for rows, lower, upper in (
        (axes, compiled["lower_bounds"], compiled["upper_bounds"]),
        (compiled["matrix"], compiled["constraint_lower"], compiled["constraint_upper"]),
    ):
        for row, low, high in zip(rows, lower, upper, strict=True):
            if low is not None:
                yield _normalized(row, low, -1, integer)
            if high is not None:
                yield _normalized(row, high, 1, integer)


def check_source_linear(*, root, model, node, compiled) -> None:
    """Recognize explicit inequalities and a single objective, not arbitrary prose.

    A source with multiple owners, renamed axes or a choice of objectives needs
    an explicit mapping. Avoid applying one subproblem's statements to another.
    """
    text = unicodedata.normalize("NFKC", question_for_validation(root))
    text = text.translate(str.maketrans({"≤": "<=", "≥": ">=", "−": "-", "×": "*", "·": "*"}))
    domains = [set(re.split(rf"\s*{_SEPARATOR}\s*", names, flags=re.I)) for names in _DOMAIN.findall(text)]
    _check_requested_optima(text, compiled)
    owners = [(part.subproblem_id, c.solver_node_id) for part in model.subproblems
              for c in getattr(part, "execution_components", ()) if c.kind == "indexed_linear"]
    labels = compiled["variable_labels"]
    if (len(model.subproblems) != 1 or owners != [(node.subproblem_id, node.node_id)] or not labels
            or len(set(labels)) != len(labels) or not all(re.fullmatch(_NAME, name) for name in labels)):
        if domains:
            raise SourceConfirmationRequired("无法逐问对应整数变量、目标和约束。请将每个独立模型的完整条件分开提交。")
        return
    if domains:
        labels = _source_axes(text, labels, domains)
        # A recognized domain can include "must be" or "只能取". Consume just that
        # declaration, leaving other conditions on the same line for verification.
        text = _DOMAIN.sub("", _MAPPING.sub("", text))
    objectives, rows = set(), []
    for clause in re.split(r"[。;\n]|\.(?!\d)", text):
        if domains and re.search(r"另有约束|附加约束|额外约束|换算|折合", clause):
            raise SourceConfirmationRequired(f"请用统一单位的明确线性式写出“{clause.strip()[:160]}”。")
    for clause in re.split(r"[。;,，；\n]|\.(?!\d)|和|且|以及|\band\b", text):
        clause = clause.strip()
        clause = _UPPER.sub("<=", clause)
        clause = _LOWER.sub(">=", clause)
        if match := _OBJECTIVE.fullmatch(clause):
            verb, expression, other, degree = match.groups()
            coefficients = _linear(expression or other, labels)
            if coefficients:
                maximize = (verb or degree).lower() in {"最大化", "maximize", "max", "大"}
                objectives.add(("maximize" if maximize else "minimize", coefficients))
                continue
        elif match := _BOUND.fullmatch(clause):
            expression, relation, rhs = match.groups()
            coefficients = _linear(expression, labels)
            if coefficients:
                if relation in ("<=", "="):
                    rows.append((coefficients, rhs, 1))
                if relation in (">=", "="):
                    rows.append((coefficients, rhs, -1))
                continue
        if domains and _RESTRICTION.search(clause):
            raise SourceConfirmationRequired(f"无法核对“{clause[:160]}”。请把这项条件写成明确的目标或约束式。")
    if len(objectives) != 1:
        if domains:
            raise SourceConfirmationRequired("需要一个明确的线性目标和优化方向。")
        return
    sense, coefficients = objectives.pop()
    if compiled["objective_sense"] != sense or tuple(Fraction(str(v)) for v in compiled["objective"]) != coefficients:
        raise ValueError("compiled objective disagrees with the explicit source objective")
    integer = compiled["integrality"] == [1] * len(labels)
    limits = set(_compiled_bounds(compiled, integer))
    if domains:
        if not integer:
            raise SourceConfirmationRequired("原题要求全部变量取非负整数，求解变量域不一致。")
        for label in labels:
            rows.append(([int(key == label) for key in labels], 0, -1))
    source_limits = set()
    for row, rhs, sign in rows:
        limit = _normalized(row, rhs, sign, integer)
        if limit not in limits:
            expression = " + ".join(f"{value} × {key}" for value, key in zip(row, labels) if value)
            raise SourceConfirmationRequired(f"求解模型缺少或改变了原始限制 {expression} {'≤' if sign == 1 else '≥'} {rhs}。")
        source_limits.add(limit)
    if domains and limits - source_limits:
        # The compiled feasible set is already a subset. Equal cardinality
        # proves that any extra constraints are redundant, even in a tie.
        reference = {
            "objective": coefficients, "objective_sense": sense, "integrality": [1] * len(labels),
            "lower_bounds": [0] * len(labels), "upper_bounds": [None] * len(labels),
            "matrix": [row for row, _ in source_limits],
            "constraint_lower": [None] * len(source_limits),
            "constraint_upper": [rhs for _, rhs in source_limits],
        }
        try:
            original = enumerate_optimum(reference)
            actual = enumerate_optimum(compiled)
        except ValueError as error:
            raise ValueError("additional restrictions could not be proved from the source") from error
        if actual.feasible_count != original.feasible_count:
            raise ValueError("additional restrictions exclude feasible points from the source")
