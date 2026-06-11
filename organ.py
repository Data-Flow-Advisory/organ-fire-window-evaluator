#!/usr/bin/env python3
"""
Fire-Window Evaluator Organ — extracted decision logic from discovery-engine.

A pure decider that validates a cloud-fire-report's ``metadata_json`` against
the canonical fire-window data contract. Extracted from
``app/services/fire_window_predicates.py`` (the Tier-1 leaf predicates) and
``app/services/fire_window_evaluator.py`` (the Tier-2 policy: KNOWN_EXIT_REASONS,
the default fire-interval budget, and the summary derivation).

Given a fire report's metadata, the organ runs every leaf predicate, derives a
summary (``all_valid``, ``violations``, ``violations_count``), and returns advice
the orchestrator can persist or gate on. The False predicate name IS the
diagnosis — no error codes, no string parsing.

Contract:
  INPUT state: {
    "meta": {                              # the cloud_fire_report metadata_json
      "fire_started_at": str,              # ISO-8601 (trailing Z allowed)
      "fire_ended_at": str,                # ISO-8601 (trailing Z allowed)
      "items_claimed": int,                # >= 0
      "items_completed": int,              # >= 0
      "items_failed": int,                 # >= 0
      "subagent_count": int,               # >= 0
      "worker_id": str,                    # non-empty
      "estimated_tokens": int | null,      # optional, >= 0 when present
      "exit_reason": str,                  # must be in known_exit_reasons
      "quota_fetch_attempt": {             # optional sub-object
        "attempted": bool,
        "success": bool,
        "error": str | null
      } | null
    } | null,
    "max_seconds": float,                  # optional, default 14400 (4h)
    "known_exit_reasons": [str]            # optional, default canonical set
  }

  context (optional, orchestrator-supplied): may carry "max_seconds" and/or
  "known_exit_reasons" overrides — state takes precedence over context, which
  takes precedence over the canonical defaults.

  OUTPUT: {
    "output": {
      "all_valid": bool,                   # every leaf predicate passed
      "violations": [str],                 # ordered names of failed predicates
      "violations_count": int,
      "evaluation": {str: bool}            # full predicate-name -> passed map
    },
    "rationale": "...",
    "self_metric": {
      "confidence": float,                 # 1.0 if meta is a dict, else 0.0
      "decision_path": str                 # "all_valid" | "violations" | "error_fallback"
    }
  }

The organ is pure:
  - Takes all inputs via JSON
  - Makes no DB/network calls
  - Returns only computed advice
  - Never raises on bad input (fail-open: a malformed report evaluates to
    all_valid=False with the offending predicates named, never an exception)
  - Stdlib-only
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime
from typing import Optional


# ---------------------------------------------------------------------------
# Policy constants (Tier-2 — extracted from fire_window_evaluator.py).
# ---------------------------------------------------------------------------

# The canonical set of exit_reason values a fire report may legitimately carry.
# Equals the set of "reason" values the /admin/workers/next-status endpoint can
# return — workers pass these through verbatim. Do NOT widen with values that
# aren't actually emitted by code.
KNOWN_EXIT_REASONS = frozenset({
    "ok",
    "cloud_workers_paused",
    "workers_paused",
    "queue_empty",
    "budget_exceeded_for_machine",
})

# The canonical budget for a single fire window: 4h, the cloud-worker default
# FIRE_INTERVAL. Used as max_seconds when no override is supplied.
DEFAULT_FIRE_INTERVAL_SECONDS = 14400  # 4h


# ---------------------------------------------------------------------------
# Tier-1 leaf predicates (pure atoms — extracted from fire_window_predicates.py).
# Each is inputs -> a checkable bool. No IO, deterministic.
# ---------------------------------------------------------------------------

def field_is_iso8601_parseable(meta: Optional[dict], key: str) -> bool:
    """True iff ``meta[key]`` exists and parses as ISO-8601 (allowing trailing Z)."""
    if not isinstance(meta, dict):
        return False
    raw = meta.get(key)
    if not isinstance(raw, str) or not raw.strip():
        return False
    try:
        datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return True
    except (ValueError, TypeError):
        return False


def fire_started_at_is_parseable(meta: Optional[dict]) -> bool:
    return field_is_iso8601_parseable(meta, "fire_started_at")


def fire_ended_at_is_parseable(meta: Optional[dict]) -> bool:
    return field_is_iso8601_parseable(meta, "fire_ended_at")


def fire_duration_seconds(meta: Optional[dict]) -> Optional[float]:
    """Duration in seconds between fire_started_at and fire_ended_at.

    None if either bound isn't parseable — that None IS the violation signal.
    """
    if not fire_started_at_is_parseable(meta):
        return None
    if not fire_ended_at_is_parseable(meta):
        return None
    assert isinstance(meta, dict)
    start = datetime.fromisoformat(str(meta["fire_started_at"]).replace("Z", "+00:00"))
    end = datetime.fromisoformat(str(meta["fire_ended_at"]).replace("Z", "+00:00"))
    return (end - start).total_seconds()


def fire_duration_is_positive(meta: Optional[dict]) -> bool:
    """True iff end > start. Catches the 'ended before started' bug class."""
    d = fire_duration_seconds(meta)
    return d is not None and d > 0


def fire_utilization_pct(meta: Optional[dict], max_seconds: float) -> Optional[float]:
    """duration / max_seconds. >1 means over budget. None if any input invalid."""
    if not isinstance(max_seconds, (int, float)) or isinstance(max_seconds, bool):
        return None
    if max_seconds <= 0:
        return None
    if not fire_duration_is_positive(meta):
        return None
    d = fire_duration_seconds(meta)
    assert d is not None and d > 0
    return d / float(max_seconds)


def fire_utilization_in_valid_range(meta: Optional[dict], max_seconds: float) -> bool:
    """True iff 0 < utilization <= 1 (positive AND within budget)."""
    u = fire_utilization_pct(meta, max_seconds)
    return u is not None and 0 < u <= 1


def int_field_is_non_negative(meta: Optional[dict], key: str) -> bool:
    """True iff ``meta[key]`` is a non-bool int >= 0.

    Bools rejected: a counter being True/False is a contract violation, not 1/0.
    """
    if not isinstance(meta, dict):
        return False
    if key not in meta:
        return False
    raw = meta[key]
    if isinstance(raw, bool):
        return False
    if not isinstance(raw, int):
        return False
    return raw >= 0


def items_claimed_is_valid(meta: Optional[dict]) -> bool:
    return int_field_is_non_negative(meta, "items_claimed")


def items_completed_is_valid(meta: Optional[dict]) -> bool:
    return int_field_is_non_negative(meta, "items_completed")


def items_failed_is_valid(meta: Optional[dict]) -> bool:
    return int_field_is_non_negative(meta, "items_failed")


def subagent_count_is_valid(meta: Optional[dict]) -> bool:
    return int_field_is_non_negative(meta, "subagent_count")


def items_completion_accounting_consistent(meta: Optional[dict]) -> bool:
    """True iff items_completed + items_failed <= items_claimed.

    Catches 'more items completed than were ever claimed'. All three counters
    must be valid first.
    """
    if not items_claimed_is_valid(meta):
        return False
    if not items_completed_is_valid(meta):
        return False
    if not items_failed_is_valid(meta):
        return False
    assert isinstance(meta, dict)
    return meta["items_completed"] + meta["items_failed"] <= meta["items_claimed"]


def string_field_is_non_empty(meta: Optional[dict], key: str) -> bool:
    """True iff ``meta[key]`` is a non-empty, non-whitespace string."""
    if not isinstance(meta, dict):
        return False
    raw = meta.get(key)
    return isinstance(raw, str) and bool(raw.strip())


def worker_id_is_present(meta: Optional[dict]) -> bool:
    return string_field_is_non_empty(meta, "worker_id")


def optional_int_field_is_valid(meta: Optional[dict], key: str) -> bool:
    """True iff ``meta[key]`` is missing/None OR a non-bool int >= 0."""
    if not isinstance(meta, dict):
        return False
    if key not in meta or meta[key] is None:
        return True
    raw = meta[key]
    if isinstance(raw, bool):
        return False
    if not isinstance(raw, int):
        return False
    return raw >= 0


def estimated_tokens_is_valid(meta: Optional[dict]) -> bool:
    return optional_int_field_is_valid(meta, "estimated_tokens")


def exit_reason_is_known(meta: Optional[dict], known_set) -> bool:
    """True iff ``meta['exit_reason']`` is in known_set."""
    if not isinstance(meta, dict):
        return False
    raw = meta.get("exit_reason")
    if not isinstance(raw, str):
        return False
    return raw in known_set


def quota_fetch_attempt_shape_is_valid(meta: Optional[dict]) -> bool:
    """True iff quota_fetch_attempt is absent/None OR a dict with the required keys.

    When present: requires {attempted: bool, success: bool}, optionally {error: str}.
    """
    if not isinstance(meta, dict):
        return False
    if "quota_fetch_attempt" not in meta:
        return True
    qa = meta["quota_fetch_attempt"]
    if qa is None:
        return True
    if not isinstance(qa, dict):
        return False
    if "attempted" not in qa or not isinstance(qa["attempted"], bool):
        return False
    if "success" not in qa or not isinstance(qa["success"], bool):
        return False
    if "error" in qa and qa["error"] is not None and not isinstance(qa["error"], str):
        return False
    return True


# ---------------------------------------------------------------------------
# Top-of-tier composition — the full fire-window data-validity evaluation.
# ---------------------------------------------------------------------------

def evaluate_fire_window(meta: Optional[dict], *, max_seconds: float, known_exit_reasons) -> dict:
    """Run every Tier-1 leaf predicate and return a named result map.

    Returns ``dict[predicate_name -> passed?]``. ``all(values())`` is the
    'data is valid' conjunction; the False keys are the diagnosis.
    """
    return {
        "fire_started_at_is_parseable": fire_started_at_is_parseable(meta),
        "fire_ended_at_is_parseable": fire_ended_at_is_parseable(meta),
        "fire_duration_is_positive": fire_duration_is_positive(meta),
        "fire_utilization_in_valid_range": fire_utilization_in_valid_range(meta, max_seconds),
        "items_claimed_is_valid": items_claimed_is_valid(meta),
        "items_completed_is_valid": items_completed_is_valid(meta),
        "items_failed_is_valid": items_failed_is_valid(meta),
        "subagent_count_is_valid": subagent_count_is_valid(meta),
        "items_completion_accounting_consistent": items_completion_accounting_consistent(meta),
        "worker_id_is_present": worker_id_is_present(meta),
        "estimated_tokens_is_valid": estimated_tokens_is_valid(meta),
        "exit_reason_is_known": exit_reason_is_known(meta, known_exit_reasons),
        "quota_fetch_attempt_shape_is_valid": quota_fetch_attempt_shape_is_valid(meta),
    }


def summarise_evaluation(evaluation: dict) -> dict:
    """Return ``{all_valid, violations_count, violations}`` for a raw eval map.

    ``violations`` preserves insertion order (= predicate-emit order), so the
    first entry is the first failure. Empty map -> vacuously all_valid.
    """
    if not isinstance(evaluation, dict):
        return {"all_valid": False, "violations_count": 0, "violations": []}
    violations = [name for name, passed in evaluation.items() if not passed]
    return {
        "all_valid": len(violations) == 0,
        "violations_count": len(violations),
        "violations": violations,
    }


# ---------------------------------------------------------------------------
# The organ entry point.
# ---------------------------------------------------------------------------

def _resolve_policy(state: dict, context: dict):
    """Resolve (max_seconds, known_exit_reasons): state > context > defaults."""
    max_seconds = DEFAULT_FIRE_INTERVAL_SECONDS
    if isinstance(context, dict) and "max_seconds" in context:
        max_seconds = context["max_seconds"]
    if "max_seconds" in state:
        max_seconds = state["max_seconds"]

    known = KNOWN_EXIT_REASONS
    raw_known = None
    if isinstance(context, dict) and context.get("known_exit_reasons") is not None:
        raw_known = context["known_exit_reasons"]
    if state.get("known_exit_reasons") is not None:
        raw_known = state["known_exit_reasons"]
    if isinstance(raw_known, (list, tuple, set, frozenset)):
        known = frozenset(str(r) for r in raw_known)
    return max_seconds, known


def decide(state: dict, context: dict | None = None) -> dict:
    """Evaluate a fire-report's metadata against the fire-window data contract.

    Args:
        state: {"meta": {...}, "max_seconds": ..., "known_exit_reasons": [...]}
        context: optional orchestrator context (may carry policy overrides)

    Returns:
        {"output": {all_valid, violations, violations_count, evaluation},
         "rationale": "...", "self_metric": {confidence, decision_path}}
    """
    context = context or {}

    try:
        state = state or {}
        meta = state.get("meta")
        max_seconds, known_exit_reasons = _resolve_policy(state, context)

        # confidence reflects whether we had a real metadata dict to judge. A
        # missing/non-dict meta means every predicate fails, but we can't claim
        # high confidence in the verdict — there was nothing to evaluate.
        confidence = 1.0 if isinstance(meta, dict) else 0.0

        evaluation = evaluate_fire_window(
            meta, max_seconds=max_seconds, known_exit_reasons=known_exit_reasons
        )
        summary = summarise_evaluation(evaluation)

        if summary["all_valid"]:
            rationale = (
                "Fire-window data is valid: all 13 leaf predicates passed "
                f"(max_seconds={max_seconds})."
            )
            decision_path = "all_valid"
        else:
            rationale = (
                f"Fire-window data is INVALID: {summary['violations_count']} "
                f"predicate(s) failed — {', '.join(summary['violations'])}. "
                "The first failed predicate name is the diagnosis."
            )
            decision_path = "violations"

        return {
            "output": {
                "all_valid": summary["all_valid"],
                "violations": summary["violations"],
                "violations_count": summary["violations_count"],
                "evaluation": evaluation,
            },
            "rationale": rationale,
            "self_metric": {
                "confidence": confidence,
                "decision_path": decision_path,
            },
        }

    except Exception as e:  # noqa: BLE001 — fail-open contract
        # A broken evaluator must never raise: report the report as invalid
        # with zero confidence rather than crashing the listener.
        return {
            "output": {
                "all_valid": False,
                "violations": [],
                "violations_count": 0,
                "evaluation": {},
            },
            "rationale": f"Decision logic error (fail-open): {e}",
            "self_metric": {
                "confidence": 0.0,
                "decision_path": "error_fallback",
            },
        }


def main() -> int:
    path = os.environ.get("ORGAN_INPUT")
    raw = open(path).read() if path else sys.stdin.read()
    try:
        payload = json.loads(raw)
        state = payload["state"]
    except Exception as e:
        print(json.dumps({"error": f"invalid input: {e}"}), file=sys.stderr)
        return 1
    print(json.dumps(decide(state, payload.get("context")), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
