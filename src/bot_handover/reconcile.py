"""Scheduled-post registry reconciliation.

Duty is not just a ledger: it is a set of scheduled posts (cron-like jobs)
that must run under exactly one officer -- the one on duty. The resting
officer runs nothing. A flip therefore transfers the whole post set, and the
registry (one JSON list: name / schedule / body_hash / enabled) is the shared
reference both officers reconcile against:

- a post added during a tenure is registered first (ledger entry, then
  registry), so it is visible to the peer before any flip;
- daily reconciliation compares registry vs actual scheduler vs ledger
  changes and warns on four drift classes: missing, extra, schedule drift,
  body-hash drift;
- at flip time the outgoing officer disables every post and produces the
  evidence list (next-run empty for each); the incoming officer enables the
  same set and verifies next-run times. "I stopped" is a claim; the empty
  next-run list is the evidence.
"""

from __future__ import annotations

from typing import Any


def _by_name(posts: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {p["name"]: p for p in posts}


def diff_posts(
    registry: list[dict[str, Any]],
    actual: list[dict[str, Any]],
) -> dict[str, list[str]]:
    """Diff the registry against what a scheduler actually has.

    Returns {"missing", "extra", "schedule_drift", "hash_drift",
    "enabled_drift"} -- each a sorted list of post names. All empty means
    the two views agree.
    """
    reg, act = _by_name(registry), _by_name(actual)
    result: dict[str, list[str]] = {
        "missing": sorted(set(reg) - set(act)),
        "extra": sorted(set(act) - set(reg)),
        "schedule_drift": [],
        "hash_drift": [],
        "enabled_drift": [],
    }
    for name in sorted(set(reg) & set(act)):
        if reg[name].get("schedule") != act[name].get("schedule"):
            result["schedule_drift"].append(name)
        if reg[name].get("body_hash") != act[name].get("body_hash"):
            result["hash_drift"].append(name)
        if bool(reg[name].get("enabled")) != bool(act[name].get("enabled")):
            result["enabled_drift"].append(name)
    return result


def has_drift(diff: dict[str, list[str]]) -> bool:
    return any(diff.values())
