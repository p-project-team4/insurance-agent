"""평가용 DB 준비에서 '무엇을 할지' 정하는 부분만 확인한다. DB 없이 돈다."""

import pytest

from eval_harness.prepare_db import data_state, decide

SCENARIO = {"sdb1_i_pt_accd": 32, "sdb1_i_pt_pmnt": 47}
EMPTY = {"sdb1_i_pt_accd": 0, "sdb1_i_pt_pmnt": 0}


def test_empty_tables() -> None:
    assert data_state(EMPTY, SCENARIO, None) == "empty"


def test_scenario_data_is_recognized_by_counts_and_subject_range() -> None:
    assert data_state(SCENARIO, SCENARIO, (9_000_101, 9_001_301)) == "scenario"


def test_other_data_when_counts_or_subject_range_differ() -> None:
    more_rows = {"sdb1_i_pt_accd": 5000, "sdb1_i_pt_pmnt": 9000}
    assert data_state(more_rows, SCENARIO, (9_000_101, 9_001_301)) == "other"
    # 행 수가 우연히 같아도 대상자 번호가 사례 범위 밖이면 다른 데이터다.
    assert data_state(SCENARIO, SCENARIO, (1_234, 9_001_301)) == "other"


@pytest.mark.parametrize(
    ("state", "replace", "action"),
    [
        ("empty", False, "load"),
        ("empty", True, "load"),
        ("scenario", False, "skip"),
        ("scenario", True, "replace"),
        ("other", False, "refuse"),  # 다른 데이터는 --replace 없이는 건드리지 않는다
        ("other", True, "replace"),
    ],
)
def test_decide(state: str, replace: bool, action: str) -> None:
    assert decide(state, replace) == action
