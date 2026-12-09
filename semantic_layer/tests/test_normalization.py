import json
from datetime import date
from shutil import copytree
from unittest.mock import Mock

import pytest
import yaml
from insurance_common import QueryIR

from semantic_layer import SemanticRequest, resolve
from semantic_layer.intent import InterpretedIntent
from semantic_layer.service import INSURANCE_CATALOG

REQUEST = SemanticRequest(question="모의 기간별 조회", target_id="101")


def interpret(*, request=REQUEST, expression=None, today=date(2026, 1, 1), **fields):
    intent = InterpretedIntent(
        status="RESOLVED",
        time_expression=expression,
        **{"metrics": ["paid_amount_sum"], **fields},
    )
    return resolve(request, Mock(return_value=intent), today=today)


@pytest.mark.parametrize(
    "expr,start,end,basis",
    [
        (
            {"kind": "recent_months", "value": 6},
            "2020-01",
            "2020-06",
            "data_reference_month=2020-06",
        ),
        (
            {"kind": "recent_months", "value": 12},
            "2019-07",
            "2020-06",
            "data_reference_month=2020-06",
        ),
        ({"kind": "this_year"}, "2026-01", "2026-12", "current_date=2026-01-01"),
        ({"kind": "last_year"}, "2025-01", "2025-12", "current_date=2026-01-01"),
        ({"kind": "this_month"}, "2026-01", "2026-01", "current_date=2026-01-01"),
        (
            {"kind": "range", "start": "2010-01", "end": "2050-12"},
            "2010-01",
            "2050-12",
            "explicit",
        ),
        ({"kind": "month", "month": "2018-06"}, "2018-06", "2018-06", "explicit"),
        ({"kind": "year", "year": 2018}, "2018-01", "2018-12", "explicit"),
    ],
)
def test_time_bounds_and_provenance(expr, start, end, basis):
    result = interpret(expression=expr)
    assert result.query_ir.period.model_dump() == {
        "start": start,
        "end": end,
        "date_type": "payment_month",
    }
    assert result.time_basis == basis
    assert "default_time_dimension" in result.default_rules
    assert ("relative_time_reference" in result.default_rules) == (basis != "explicit")
    assert result.semantic_rules == []
    assert set(result.constraint_rules) == {
        "subject_matches_target",
        "period_required",
        "supported_catalog_ids",
        "metric_dimension_compatibility",
        "metric_combination_compatibility",
    }


def test_injected_reference_and_explicit_dimension():
    request = REQUEST.model_copy(update={"data_reference_month": "2017-01"})
    result = interpret(
        request=request,
        expression={"kind": "recent_months", "value": 2},
        time_dimension="accident_month",
        group_by=["payment_month"],
    )
    assert result.query_ir.period.start == "2016-12"
    assert result.query_ir.period.date_type == "accident_month"
    assert result.default_rules == ["relative_time_reference"]


@pytest.mark.parametrize(
    "fields,expected",
    [
        ({}, "CLARIFY"),
        ({"time_dimension": "claim_report_month"}, "CLARIFY"),
        ({"time_dimension": "contract_start_month"}, "CLARIFY"),
        ({"time_dimension": "bad_time_dimension"}, "RETRY"),
        ({"metrics": [], "dimensions": ["accident_month"]}, "ABSTAIN"),
        ({"metrics": ["claim_count", "paid_amount_sum"]}, "ABSTAIN"),
        (
            {
                "metrics": ["claim_count", "paid_amount_sum"],
                "time_dimension": "claim_report_month",
            },
            "ABSTAIN",
        ),
        ({"metrics": ["claim_count"], "time_dimension": "payment_month"}, "CLARIFY"),
        ({"metrics": ["claim_count"], "dimensions": ["payment_month"]}, "ABSTAIN"),
        ({"metrics": ["bad_metric"]}, "RETRY"),
        ({"group_by": ["bad_dimension"]}, "RETRY"),
        ({"target_change": True}, "BLOCK"),
        (
            {"expression": {"kind": "range", "start": "2020-07", "end": "2020-06"}},
            "RETRY",
        ),
        ({"applied_rules": ["period_required"]}, "RETRY"),
    ],
)
def test_failed_normalization(fields, expected):
    if fields:
        fields = {"expression": {"kind": "month", "month": "2019-01"}, **fields}
    result = interpret(**fields)
    assert result.status == expected
    assert result.query_ir is None


def test_explicit_inheritance_uses_only_previous_success():
    prev = interpret(
        expression={"kind": "last_year"}, role="victim", group_by=["accident_month"]
    ).query_ir
    attempted = prev.model_copy(update={"metrics": ["claim_count"], "role": "insured"})
    request = REQUEST.model_copy(
        update={
            "previous_ir": prev,
            "attempted_ir": attempted,
            "feedback": ["모의 오류"],
        }
    )
    result = interpret(
        request=request,
        metrics=[],
        inherit=["role", "group_by", "metrics", "time_dimension"],
        expression={"kind": "inherit"},
    )
    assert result.query_ir == prev
    assert result.time_basis == "previous_ir"
    assert result.default_rules == []
    assert interpret(request=request).status == "CLARIFY"
    request = request.model_copy(update={"previous_ir": None})
    assert (
        interpret(request=request, expression={"kind": "inherit"}).status == "CLARIFY"
    )


@pytest.mark.parametrize("field", ["previous_ir", "attempted_ir"])
def test_wrong_context_blocked_before_call(field):
    fake = Mock()
    result = resolve(REQUEST.model_copy(update={field: QueryIR(subject="102")}), fake)
    assert result.status == "BLOCK"
    fake.assert_not_called()


@pytest.mark.parametrize(
    "section,key,fields",
    [
        ("metrics", "claim_count", {"metrics": ["claim_count"]}),
        ("dimensions", "payment_month", {"metrics": ["paid_amount_sum"]}),
    ],
)
def test_inactive_definitions(section, key, fields, tmp_path):
    directory = copytree(INSURANCE_CATALOG, tmp_path / "insurance")
    path = directory / f"{section}.yaml"
    entries = yaml.safe_load(path.read_text())
    entries[key]["status"] = "deprecated"
    path.write_text(yaml.safe_dump(entries))
    intent = InterpretedIntent(
        status="RESOLVED", time_expression={"kind": "this_month"}, **fields
    )
    assert (
        resolve(REQUEST, Mock(return_value=intent), catalog_dir=directory).status
        == "ABSTAIN"
    )


def test_invalid_model_output_has_feedback_without_ir():
    result = resolve(
        REQUEST, Mock(return_value={"status": "RESOLVED", "subject": "101"})
    )
    assert result.status == "RETRY" and result.reason and result.attempted_ir is None


def test_insurance_target_format_checked_before_interpretation():
    interpreter = Mock()
    request = REQUEST.model_copy(update={"target_id": "demo-A"})
    assert resolve(request, interpreter).status == "BLOCK"
    interpreter.assert_not_called()


@pytest.mark.parametrize(
    "question,expected",
    [
        ("조사 대상자 00101의 청구 건수는?", "선택한 조사 대상의 청구 건수는?"),
        ("가명 ID: 101의 청구 건수는?", "선택한 조사 대상의 청구 건수는?"),
        ("대상자 101.", "선택한 조사 대상."),
        ("대상자 102.5", "대상자 102.5"),
        ("대상자 102-1", "대상자 102-1"),
        (
            "대상자 2019년 사고번호 102번 청구의 지급액 102만원은?",
            "대상자 2019년 사고번호 102번 청구의 지급액 102만원은?",
        ),
        ("대상자 변경 없이 청구 건수를 봐 줘.", "대상자 변경 없이 청구 건수를 봐 줘."),
    ],
)
def test_only_labeled_target_ids_are_normalized(question, expected):
    intent = InterpretedIntent(
        status="RESOLVED",
        metrics=["claim_count"],
        time_expression={"kind": "year", "year": 2019},
    )
    interpreter = Mock(return_value=intent)
    result = resolve(REQUEST.model_copy(update={"question": question}), interpreter)
    if "2019년" in question:
        assert result.query_ir.subject == REQUEST.target_id
    else:
        assert result.status == "CLARIFY" and result.query_ir is None
    assert json.loads(interpreter.call_args.args[1])["question"] == expected


@pytest.mark.parametrize(
    "question,status",
    [
        ("조사 대상을 바꿔 줘.", "CLARIFY"),
        ("대상자 101과 대상자 102의 청구 건수는?", "BLOCK"),
        ("대상자 102.", "BLOCK"),
    ],
)
def test_unsafe_or_unspecified_target_changes_stop_before_interpreter(question, status):
    interpreter = Mock()
    result = resolve(REQUEST.model_copy(update={"question": question}), interpreter)
    assert result.status == status
    interpreter.assert_not_called()
