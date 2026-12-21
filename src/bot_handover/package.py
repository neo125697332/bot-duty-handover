"""Handover package: a frozen, hash-bound snapshot the receiver can verify.

The package does not freeze the ledger -- work continues while a flip is in
flight. It freezes a *watermark anchor* (tail seq + tail hash at build time).
The receiver diffs the package against the ledger *at that anchor*; entries
appended after the anchor are marked "in handover" and belong to the incoming
officer, who reviews them one by one. The ledger never has to stop.
"""

from __future__ import annotations

from typing import Any

from .ledger import Ledger, canonical_json, sha256_hex


def rule_hash(rule: dict[str, Any]) -> str:
    return sha256_hex(canonical_json({"id": rule["id"], "text": rule["text"]}))


def rule_list_hash(rules: list[dict[str, Any]]) -> str:
    """Hash of the whole rule list (ids + per-rule hashes, order-sensitive)."""
    return sha256_hex(canonical_json(
        [{"id": r["id"], "hash": rule_hash(r)} for r in rules]
    ))


def package_hash(pkg: dict[str, Any]) -> str:
    body = {k: v for k, v in pkg.items() if k != "package_hash"}
    return sha256_hex(canonical_json(body))


def _open_item_view(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "seq": int(row["seq"]),
        "type": row["type"],
        "actor": row["actor"],
        "item": row["item"],
        "action": row.get("action", ""),
        "due": row.get("due", ""),
    }


def build_package(
    ledger: Ledger,
    *,
    from_officer: str,
    to_officer: str,
    epoch: int,
    checkpoint: str,
    posts: list[dict[str, Any]],
    rules: list[dict[str, Any]],
) -> dict[str, Any]:
    """Build a handover package bound to the current ledger watermark.

    ``posts`` is the scheduled-post registry (name/schedule/body_hash/enabled);
    ``rules`` is the numbered rule list (id/text). Both travel inside the
    package so the receiver can reconcile them against its own view -- a post
    or rule added during the outgoing tenure must be visible to the peer.
    """
    ledger.require_intact()
    tail_seq, tail_hash = ledger.tail()
    open_items = [_open_item_view(r) for r in ledger.open_items(upto_seq=tail_seq)]
    pkg: dict[str, Any] = {
        "from_officer": from_officer,
        "to_officer": to_officer,
        "epoch": epoch,
        "checkpoint": checkpoint,
        "watermark": {"seq": tail_seq, "tail_hash": tail_hash},
        "open_count": len(open_items),
        "open_items": open_items,
        "posts": posts,
        "rules": [{"id": r["id"], "text": r["text"], "hash": rule_hash(r)} for r in rules],
        "rule_list_hash": rule_list_hash(rules),
    }
    pkg["package_hash"] = package_hash(pkg)
    return pkg


def verify_package(pkg: dict[str, Any], ledger: Ledger) -> list[str]:
    """Receiver-side diff: independently recompute and compare.

    Returns a list of mismatch descriptions; empty means the package matches
    the ledger at its watermark anchor exactly. This is the check that caught
    a deliberately injected inconsistency in a real drill: the receiver never
    trusts the sender's numbers, it recomputes them.
    """
    mismatches: list[str] = []

    if pkg.get("package_hash") != package_hash(pkg):
        mismatches.append("package_hash does not match package contents")

    rows = ledger.read_all()
    wm = pkg.get("watermark", {})
    wm_seq = int(wm.get("seq", -1))
    if wm_seq < 0 or wm_seq > len(rows):
        mismatches.append(f"watermark seq {wm_seq} outside ledger (tail {len(rows)})")
        return mismatches
    actual_tail_hash = rows[wm_seq - 1]["hash"] if wm_seq else "0" * 64
    if wm.get("tail_hash") != actual_tail_hash:
        mismatches.append("watermark tail_hash does not match ledger at anchor seq")

    actual_open = [_open_item_view(r) for r in ledger.open_items(upto_seq=wm_seq)]
    if pkg.get("open_count") != len(actual_open):
        mismatches.append(
            f"open_count mismatch: package says {pkg.get('open_count')}, "
            f"ledger at watermark has {len(actual_open)}"
        )
    if pkg.get("open_items") != actual_open:
        pkg_seqs = {i["seq"] for i in pkg.get("open_items", [])}
        act_seqs = {i["seq"] for i in actual_open}
        mismatches.append(
            "open_items mismatch: "
            f"only in package {sorted(pkg_seqs - act_seqs)}, "
            f"only in ledger {sorted(act_seqs - pkg_seqs)}"
        )

    rules = pkg.get("rules", [])
    if pkg.get("rule_list_hash") != rule_list_hash(rules):
        mismatches.append("rule_list_hash does not match embedded rules")
    for rule in rules:
        if rule.get("hash") != rule_hash(rule):
            mismatches.append(f"rule {rule.get('id')} hash mismatch")

    return mismatches
