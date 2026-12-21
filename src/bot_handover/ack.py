"""Acknowledgement: the receiver signs for exactly one package, by hash.

An ack binds four elements -- confirmer, checkpoint, package hash, ledger
tail seq -- plus the rule-list hash and a rule-by-rule restatement. Signing a
hash alone is ceremony; restating each core rule in one line of the receiver's
own words is what proves the rules were actually read. In our real flips the
receiver restated 17 core rules item by item before the flip was allowed.

Two tiers keep this honest without making it heavy: unchanged stock rules are
signed by id + hash (machine-checked), while rules added or changed during
the outgoing tenure must be restated. A missing restatement invalidates the ack.
"""

from __future__ import annotations

from typing import Any, Iterable, Optional

from .ledger import canonical_json, sha256_hex
from .package import package_hash


def ack_hash(ack: dict[str, Any]) -> str:
    body = {k: v for k, v in ack.items() if k != "ack_hash"}
    return sha256_hex(canonical_json(body))


def build_ack(
    pkg: dict[str, Any],
    *,
    confirmer: str,
    restatements: dict[str, str],
) -> dict[str, Any]:
    """Build an ack bound to ``pkg``. ``restatements`` maps rule id -> one-line
    understanding in the confirmer's own words."""
    ack: dict[str, Any] = {
        "confirmer": confirmer,
        "checkpoint": pkg["checkpoint"],
        "package_hash": pkg["package_hash"],
        "ledger_tail_seq": pkg["watermark"]["seq"],
        "rule_list_hash": pkg["rule_list_hash"],
        "restatements": dict(restatements),
    }
    ack["ack_hash"] = ack_hash(ack)
    return ack


def verify_ack(
    ack: dict[str, Any],
    pkg: dict[str, Any],
    *,
    changed_rule_ids: Optional[Iterable[str]] = None,
) -> list[str]:
    """Verify an ack against the package it claims to sign.

    ``changed_rule_ids``: rules added/changed in the outgoing tenure that must
    be restated. When omitted, every rule in the package must be restated.
    Returns a list of errors; empty means the ack is valid.
    """
    errors: list[str] = []

    if ack.get("ack_hash") != ack_hash(ack):
        errors.append("ack_hash does not match ack contents")
    if ack.get("package_hash") != pkg.get("package_hash"):
        errors.append("ack is bound to a different package hash")
    if pkg.get("package_hash") != package_hash(pkg):
        errors.append("package contents do not match package_hash")
    if ack.get("checkpoint") != pkg.get("checkpoint"):
        errors.append("ack checkpoint does not match package checkpoint")
    if ack.get("ledger_tail_seq") != pkg.get("watermark", {}).get("seq"):
        errors.append("ack ledger_tail_seq does not match package watermark")
    if ack.get("rule_list_hash") != pkg.get("rule_list_hash"):
        errors.append("ack rule_list_hash does not match package rule list")
    if not ack.get("confirmer"):
        errors.append("ack has no confirmer")

    required = (
        list(changed_rule_ids)
        if changed_rule_ids is not None
        else [r["id"] for r in pkg.get("rules", [])]
    )
    restatements = ack.get("restatements", {})
    for rule_id in required:
        text = str(restatements.get(rule_id, "")).strip()
        if not text:
            errors.append(f"missing restatement for rule {rule_id}")

    return errors
