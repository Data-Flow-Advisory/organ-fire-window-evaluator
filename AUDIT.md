# Corpus + OSS audit — 2026-06-11

Per the operator's standing requirement that every organ carries `corpus_checked`
+ `oss_checked` dates. Stamped in `ports.json` `_checked` block. This is a
freshness check + flag, not a rebuild.

## (A) Corpus — DUPLICATE ⚠️

**Verdict:** `DUPLICATE`
**Ref:** [`Data-Flow-Advisory/organ-fire-window-predicates`](https://github.com/Data-Flow-Advisory/organ-fire-window-predicates) (private)

`organ-fire-window-predicates` (created `2026-06-10T20:58Z`, ~4 hours before this
repo's `2026-06-11T00:02Z`) extracts the **same** fire-window metadata validation,
with the **same 13 leaf-predicate names**, from the **same** discovery-engine
source. The two organs are functionally identical with only cosmetic I/O-envelope
differences:

| | this repo (`evaluator`) | `predicates` |
|---|---|---|
| input key | `state.meta` | `state.fire_metadata` |
| valid flag | `output.all_valid` | `output.is_valid` |
| extras | `violations_count`, Tier-2 policy | `metrics{duration,util_pct}` |
| self_metric | `decision_path` | `checks_evaluated/passed` |
| visibility | public | private |

The shared 13 predicates: `fire_started_at_is_parseable`,
`fire_ended_at_is_parseable`, `fire_duration_is_positive`,
`fire_utilization_in_valid_range`, `items_claimed_is_valid`,
`items_completed_is_valid`, `items_failed_is_valid`,
`items_completion_accounting_consistent`, `subagent_count_is_valid`,
`worker_id_is_present`, `estimated_tokens_is_valid`, `exit_reason_is_known`,
`quota_fetch_attempt_shape_is_valid`.

**This `evaluator` is the strict superset** — it additionally carries the Tier-2
policy from `fire_window_evaluator.py` (`KNOWN_EXIT_REASONS`, the
`exit_reason_is_known` predicate, the default 4h budget, and the summary
derivation). Recommendation: **consolidate on this evaluator; deprecate/archive
`organ-fire-window-predicates`.** Tracking issue opened on this repo.

> Sibling repos `organ-fire-window-gates` / `organ-fire-window-gates-v2` are **not**
> duplicates — they extract `fire_window_gates.py` (which readiness gates are open),
> a different source module and capability.

## (B) OSS — KEEP ✅

**Verdict:** `KEEP` (no adopt-candidate)
**Class surveyed:** `jsonschema` (MIT), `pydantic` (MIT), `cerberus`, `voluptuous`

No off-the-shelf library supersedes this organ. Generic JSON validators cover
field-shape checks, but the load-bearing logic here is **cross-field**
(`fire_duration_is_positive` = end > start; `items_completion_accounting_consistent`
= completed + failed ≤ claimed; `fire_utilization_in_valid_range`). Expressing those
in JSON Schema needs custom keywords; in pydantic needs model-validators — i.e.
~the same custom code we already have. Adopting any of them would:

1. add a third-party dependency, breaking the deliberate **stdlib-only / Python 3.7+**
   purity contract;
2. still require bespoke cross-field code;
3. lose the **"failed predicate name *is* the diagnosis"** property the orchestrator's
   two-organs-on-the-same-input compare layer relies on.

Net: marginal benefit, real cost. Keep the bespoke organ; re-survey on the next
sweep.
