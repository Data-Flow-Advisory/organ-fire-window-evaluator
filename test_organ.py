"""
Pytest test suite for the fire-window evaluator organ.

Tests cover:
  - Each Tier-1 leaf predicate (pass + fail cases)
  - The full evaluation conjunction (all_valid) and violation ordering
  - Policy resolution (max_seconds / known_exit_reasons; state > context > default)
  - Optional-field handling (estimated_tokens, quota_fetch_attempt)
  - Bool-as-int rejection on counters
  - Fail-open behaviour on missing / malformed meta
  - self_metric confidence + decision_path
"""

import copy
import pytest

from organ import (
    DEFAULT_FIRE_INTERVAL_SECONDS,
    KNOWN_EXIT_REASONS,
    decide,
)


def _valid_meta():
    """A fully-valid fire-report metadata blob."""
    return {
        "fire_started_at": "2026-06-10T10:00:00Z",
        "fire_ended_at": "2026-06-10T11:00:00Z",  # 1h of a 4h budget
        "items_claimed": 5,
        "items_completed": 4,
        "items_failed": 1,
        "subagent_count": 3,
        "worker_id": "mac-A1B2C3-1",
        "estimated_tokens": 1_000_000,
        "exit_reason": "ok",
        "quota_fetch_attempt": {"attempted": True, "success": True},
    }


class TestHappyPath:
    def test_fully_valid_report(self):
        result = decide({"meta": _valid_meta()})
        assert result["output"]["all_valid"] is True
        assert result["output"]["violations"] == []
        assert result["output"]["violations_count"] == 0
        assert result["self_metric"]["confidence"] == 1.0
        assert result["self_metric"]["decision_path"] == "all_valid"

    def test_evaluation_map_has_all_13_predicates(self):
        result = decide({"meta": _valid_meta()})
        assert len(result["output"]["evaluation"]) == 13
        assert all(result["output"]["evaluation"].values())

    def test_optional_estimated_tokens_absent_is_ok(self):
        meta = _valid_meta()
        del meta["estimated_tokens"]
        result = decide({"meta": meta})
        assert result["output"]["all_valid"] is True

    def test_optional_estimated_tokens_null_is_ok(self):
        meta = _valid_meta()
        meta["estimated_tokens"] = None
        result = decide({"meta": meta})
        assert result["output"]["all_valid"] is True

    def test_optional_quota_fetch_attempt_absent_is_ok(self):
        meta = _valid_meta()
        del meta["quota_fetch_attempt"]
        result = decide({"meta": meta})
        assert result["output"]["all_valid"] is True


class TestTimestampPredicates:
    def test_unparseable_start(self):
        meta = _valid_meta()
        meta["fire_started_at"] = "not-a-date"
        result = decide({"meta": meta})
        assert result["output"]["all_valid"] is False
        assert "fire_started_at_is_parseable" in result["output"]["violations"]

    def test_missing_end(self):
        meta = _valid_meta()
        del meta["fire_ended_at"]
        result = decide({"meta": meta})
        assert "fire_ended_at_is_parseable" in result["output"]["violations"]

    def test_ended_before_started(self):
        meta = _valid_meta()
        meta["fire_started_at"] = "2026-06-10T11:00:00Z"
        meta["fire_ended_at"] = "2026-06-10T10:00:00Z"
        result = decide({"meta": meta})
        assert result["output"]["all_valid"] is False
        assert "fire_duration_is_positive" in result["output"]["violations"]

    def test_zero_duration_is_not_positive(self):
        meta = _valid_meta()
        meta["fire_ended_at"] = meta["fire_started_at"]
        result = decide({"meta": meta})
        assert "fire_duration_is_positive" in result["output"]["violations"]


class TestUtilization:
    def test_over_budget_fails_range(self):
        # 5h fire against the 4h default budget -> utilization > 1
        meta = _valid_meta()
        meta["fire_ended_at"] = "2026-06-10T15:00:00Z"  # 5h
        result = decide({"meta": meta})
        assert "fire_utilization_in_valid_range" in result["output"]["violations"]

    def test_custom_max_seconds_makes_it_valid(self):
        # Same 5h fire, but a 6h budget via state override -> back in range
        meta = _valid_meta()
        meta["fire_ended_at"] = "2026-06-10T15:00:00Z"  # 5h = 18000s
        result = decide({"meta": meta, "max_seconds": 21600})  # 6h
        assert result["output"]["all_valid"] is True

    def test_max_seconds_via_context(self):
        meta = _valid_meta()
        meta["fire_ended_at"] = "2026-06-10T15:00:00Z"  # 5h
        result = decide({"meta": meta}, {"max_seconds": 21600})
        assert result["output"]["all_valid"] is True

    def test_state_max_seconds_overrides_context(self):
        meta = _valid_meta()
        meta["fire_ended_at"] = "2026-06-10T15:00:00Z"  # 5h
        # context says 6h (would pass), state says 4h (would fail) -> state wins
        result = decide({"meta": meta, "max_seconds": 14400}, {"max_seconds": 21600})
        assert "fire_utilization_in_valid_range" in result["output"]["violations"]


class TestCounters:
    def test_negative_counter_fails(self):
        meta = _valid_meta()
        meta["items_claimed"] = -1
        result = decide({"meta": meta})
        assert "items_claimed_is_valid" in result["output"]["violations"]

    def test_bool_counter_rejected(self):
        # True is an int in Python; a counter being a bool is a contract breach
        meta = _valid_meta()
        meta["items_completed"] = True
        result = decide({"meta": meta})
        assert "items_completed_is_valid" in result["output"]["violations"]

    def test_string_counter_rejected(self):
        meta = _valid_meta()
        meta["subagent_count"] = "3"
        result = decide({"meta": meta})
        assert "subagent_count_is_valid" in result["output"]["violations"]

    def test_accounting_inconsistent(self):
        # completed + failed > claimed
        meta = _valid_meta()
        meta["items_claimed"] = 2
        meta["items_completed"] = 3
        meta["items_failed"] = 1
        result = decide({"meta": meta})
        assert "items_completion_accounting_consistent" in result["output"]["violations"]

    def test_accounting_boundary_equal_is_valid(self):
        meta = _valid_meta()
        meta["items_claimed"] = 5
        meta["items_completed"] = 4
        meta["items_failed"] = 1
        result = decide({"meta": meta})
        assert result["output"]["evaluation"]["items_completion_accounting_consistent"] is True


class TestOptionalAndVocab:
    def test_negative_estimated_tokens_fails(self):
        meta = _valid_meta()
        meta["estimated_tokens"] = -5
        result = decide({"meta": meta})
        assert "estimated_tokens_is_valid" in result["output"]["violations"]

    def test_unknown_exit_reason_fails(self):
        meta = _valid_meta()
        meta["exit_reason"] = "made_up_reason"
        result = decide({"meta": meta})
        assert "exit_reason_is_known" in result["output"]["violations"]

    def test_custom_known_exit_reasons_via_state(self):
        meta = _valid_meta()
        meta["exit_reason"] = "made_up_reason"
        result = decide({"meta": meta, "known_exit_reasons": ["made_up_reason"]})
        assert result["output"]["evaluation"]["exit_reason_is_known"] is True

    def test_every_canonical_exit_reason_is_accepted(self):
        for reason in KNOWN_EXIT_REASONS:
            meta = _valid_meta()
            meta["exit_reason"] = reason
            result = decide({"meta": meta})
            assert result["output"]["evaluation"]["exit_reason_is_known"] is True

    def test_malformed_quota_fetch_attempt_missing_key(self):
        meta = _valid_meta()
        meta["quota_fetch_attempt"] = {"attempted": True}  # no 'success'
        result = decide({"meta": meta})
        assert "quota_fetch_attempt_shape_is_valid" in result["output"]["violations"]

    def test_quota_fetch_attempt_non_bool_flag(self):
        meta = _valid_meta()
        meta["quota_fetch_attempt"] = {"attempted": "yes", "success": True}
        result = decide({"meta": meta})
        assert "quota_fetch_attempt_shape_is_valid" in result["output"]["violations"]

    def test_quota_fetch_attempt_with_error_string_ok(self):
        meta = _valid_meta()
        meta["quota_fetch_attempt"] = {
            "attempted": True, "success": False, "error": "timeout"
        }
        result = decide({"meta": meta})
        assert result["output"]["evaluation"]["quota_fetch_attempt_shape_is_valid"] is True

    def test_empty_worker_id_fails(self):
        meta = _valid_meta()
        meta["worker_id"] = "   "
        result = decide({"meta": meta})
        assert "worker_id_is_present" in result["output"]["violations"]


class TestFailOpen:
    def test_meta_none_is_all_invalid_low_confidence(self):
        result = decide({"meta": None})
        assert result["output"]["all_valid"] is False
        assert result["self_metric"]["confidence"] == 0.0
        # Every leaf should have failed
        assert result["output"]["violations_count"] == 13

    def test_meta_missing_entirely(self):
        result = decide({})
        assert result["output"]["all_valid"] is False
        assert result["self_metric"]["confidence"] == 0.0

    def test_meta_wrong_type(self):
        result = decide({"meta": "not-a-dict"})
        assert result["output"]["all_valid"] is False
        assert result["self_metric"]["confidence"] == 0.0

    def test_none_state_does_not_raise(self):
        result = decide(None)
        assert result["output"]["all_valid"] is False
        assert result["self_metric"]["confidence"] == 0.0

    def test_does_not_raise_on_garbage_input(self):
        # Should never raise — fail-open contract
        for bad in [None, {}, {"meta": 42}, {"meta": []}, {"meta": {"x": object()}}]:
            result = decide(bad)
            assert "output" in result
            assert result["output"]["all_valid"] is False


class TestViolationOrdering:
    def test_first_violation_is_first_failing_predicate(self):
        # Break the very first predicate (start timestamp) + a later one
        meta = _valid_meta()
        meta["fire_started_at"] = "bad"
        meta["worker_id"] = ""
        result = decide({"meta": meta})
        violations = result["output"]["violations"]
        # fire_started_at_is_parseable is emitted before worker_id_is_present
        assert violations.index("fire_started_at_is_parseable") < violations.index("worker_id_is_present")


class TestDeterminism:
    def test_same_input_same_output(self):
        meta = _valid_meta()
        a = decide({"meta": copy.deepcopy(meta)})
        b = decide({"meta": copy.deepcopy(meta)})
        assert a == b


class TestContractShape:
    def test_output_keys_present(self):
        result = decide({"meta": _valid_meta()})
        assert set(result.keys()) == {"output", "rationale", "self_metric"}
        assert set(result["output"].keys()) == {
            "all_valid", "violations", "violations_count", "evaluation"
        }
        assert set(result["self_metric"].keys()) == {"confidence", "decision_path"}

    def test_default_budget_constant(self):
        assert DEFAULT_FIRE_INTERVAL_SECONDS == 14400


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
