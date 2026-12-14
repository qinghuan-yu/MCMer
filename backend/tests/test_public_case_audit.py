from copy import deepcopy

import pytest


@pytest.fixture
def solution():
    return {"decision_values": {"aa": 1, "bb": 3}, "objective_value": 861,
            "compiled_model": {"variable_labels": ["aa", "bb"], "integrality": [1, 1],
                "lower_bounds": [0, 0], "upper_bounds": [1, 33], "objective_sense": "maximize",
                "objective": [783, 26], "matrix": [[-1566, -52]], "constraint_lower": [-1764],
                "constraint_upper": [None]}}


def test_pails_accepts_reordered_variables_and_equivalent_scaled_capacity(solution):
    from scripts.check_public_case import pails
    check = pails(solution)
    assert check["small"] == 3 and check["medium"] == 1
    assert check["feasible"] == 38 and check["optimum"] == 861


@pytest.mark.parametrize(("field", "value"), [
    ("integrality", [1, 0]), ("objective", [783, 27]), ("lower_bounds", [None, 0]),
    ("upper_bounds", [1, 3]), ("constraint_lower", [-1768]), ("constraint_lower", [-1722]),
])
def test_matching_answer_does_not_excuse_wrong_original_problem(solution, field, value):
    from scripts.check_public_case import pails
    wrong = deepcopy(solution)
    wrong["compiled_model"][field] = value
    with pytest.raises(ValueError):
        pails(wrong)
