# Fire-Window Evaluator Organ

A pure decider that validates a cloud-fire-report's `metadata_json` against the
canonical fire-window data contract. Extracted from discovery-engine
(`app/services/fire_window_predicates.py` — the Tier-1 leaf predicates — and
`app/services/fire_window_evaluator.py` — the Tier-2 policy: `KNOWN_EXIT_REASONS`,
the default 4h fire budget, and the summary derivation).

## What it does

Every time a cloud worker finishes a fire window it POSTs a `cloud_fire_report`
with a `metadata_json` blob. This organ runs **13 pure leaf predicates** over
that blob and reports whether the report is structurally valid. The name of any
failed predicate **is** the diagnosis — no error codes, no string parsing.

The 13 predicates:

| Predicate | Checks |
|-----------|--------|
| `fire_started_at_is_parseable` | `fire_started_at` is ISO-8601 |
| `fire_ended_at_is_parseable` | `fire_ended_at` is ISO-8601 |
| `fire_duration_is_positive` | end > start (catches "ended before started") |
| `fire_utilization_in_valid_range` | `0 < duration/max_seconds <= 1` (within budget) |
| `items_claimed_is_valid` | non-bool int ≥ 0 |
| `items_completed_is_valid` | non-bool int ≥ 0 |
| `items_failed_is_valid` | non-bool int ≥ 0 |
| `subagent_count_is_valid` | non-bool int ≥ 0 |
| `items_completion_accounting_consistent` | `completed + failed <= claimed` |
| `worker_id_is_present` | non-empty string |
| `estimated_tokens_is_valid` | absent/None, or non-bool int ≥ 0 |
| `exit_reason_is_known` | in `known_exit_reasons` |
| `quota_fetch_attempt_shape_is_valid` | absent/None, or `{attempted:bool, success:bool, error?:str}` |

## Input contract

```json
{
  "state": {
    "meta": {
      "fire_started_at": "2026-06-10T10:00:00Z",
      "fire_ended_at": "2026-06-10T11:30:00Z",
      "items_claimed": 5,
      "items_completed": 4,
      "items_failed": 1,
      "subagent_count": 3,
      "worker_id": "mac-A1B2C3-1",
      "estimated_tokens": 2000000,
      "exit_reason": "ok",
      "quota_fetch_attempt": {"attempted": true, "success": true}
    },
    "max_seconds": 14400,
    "known_exit_reasons": ["ok", "queue_empty", "workers_paused",
                           "cloud_workers_paused", "budget_exceeded_for_machine"]
  }
}
```

### Fields

- **meta** (dict | null): the fire-report `metadata_json`. `null`/missing/non-dict
  is handled fail-open — every predicate fails and `confidence` drops to 0.0.
- **max_seconds** (float, optional): the fire-window budget. Default `14400` (4h,
  the cloud-worker `FIRE_INTERVAL`). Used by `fire_utilization_in_valid_range`.
- **known_exit_reasons** (list[str], optional): the accepted `exit_reason`
  vocabulary. Defaults to the canonical set baked into the organ.

Policy precedence for `max_seconds` / `known_exit_reasons`:
**`state` > `context` > built-in default.** (`context` is the optional second
argument the orchestrator may pass.)

## Output contract

```json
{
  "output": {
    "all_valid": true,
    "violations": [],
    "violations_count": 0,
    "evaluation": {
      "fire_started_at_is_parseable": true,
      "...": true
    }
  },
  "rationale": "Fire-window data is valid: all 13 leaf predicates passed (max_seconds=14400).",
  "self_metric": {
    "confidence": 1.0,
    "decision_path": "all_valid"
  }
}
```

- **output.all_valid** (bool): every leaf predicate passed.
- **output.violations** (list[str]): ordered names of failed predicates
  (emit order = predicate-file order, so `violations[0]` is the first failure).
- **output.violations_count** (int).
- **output.evaluation** (dict): the full `predicate_name -> passed?` map.
- **rationale** (str): human-readable, derivable from state alone.
- **self_metric.confidence** (float): `1.0` when `meta` is a dict, else `0.0`
  (nothing real to evaluate).
- **self_metric.decision_path** (str): `"all_valid"`, `"violations"`, or
  `"error_fallback"`.

## Usage

### Run on a sample

```bash
ORGAN_INPUT=samples/valid_fire.json python organ.py
```

### Run tests

```bash
pip install pytest
pytest -v
```

### Integration into discovery-engine

The organ is pure and makes no DB calls. In the `cloud_fire_report` after_insert
listener:

```python
import json, subprocess

state = {"meta": platform_event.metadata_json}  # max_seconds defaults to 4h
result = subprocess.run(
    ["python", "organ.py"],
    input=json.dumps({"state": state}),
    capture_output=True, text=True,
)
out = json.loads(result.stdout)
# Persist a FireWindowEvaluation row:
#   all_valid        = out["output"]["all_valid"]
#   violations_json  = out["output"]["violations"]
#   evaluation_json  = out["output"]["evaluation"]
```

## Design principles

- **Pure**: all inputs via JSON; no DB/network; returns only computed advice.
- **Fail-open**: a malformed report evaluates to `all_valid=False` with the
  offending predicates named — never an exception. The listener's
  `PlatformEvent` insert must always succeed.
- **Deterministic**: same input → same output.
- **Stdlib-only**: no external dependencies (Python 3.7+).

## Samples

- `valid_fire.json` — a clean, fully-valid fire report (`all_valid=true`).
- `over_budget_and_bad_accounting.json` — a 6h fire (over the 4h budget) with
  `completed+failed > claimed`; trips `fire_utilization_in_valid_range` and
  `items_completion_accounting_consistent`.
- `missing_meta_fail_open.json` — `meta: null`; demonstrates the fail-open path
  (all 13 violations, `confidence=0.0`).

## Provenance

Extracted 2026-06-10 from discovery-engine's Tier-1/Tier-2 fire-window
validation. The canonical `KNOWN_EXIT_REASONS` and the 4h `DEFAULT_FIRE_INTERVAL_SECONDS`
mirror the source policy; do not widen the exit-reason set with values not
actually emitted by the `/admin/workers/next-status` endpoint.
