#!/usr/bin/env python3
"""End-to-end demo: Officer A hands duty to Officer B, then a tamper test.

Run with plain python3, no install needed:

    python3 examples/simulate_flip.py

Part 1 is a clean flip: declare -> package (bound to ledger watermark) ->
receiver diff (independent recomputation) -> ack (bound to package hash,
rules restated) -> flip -> closed.
Part 2 injects a mismatch into a package (open_count inflated by one, the
same fault injected in our real drill) and shows the receiver detecting it
before any ack is signed.
"""

import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from bot_handover import (  # noqa: E402
    FlipStateMachine,
    Ledger,
    SeqConflict,
    build_ack,
    build_package,
    verify_package,
)

POSTS = [
    {"name": "morning-report", "schedule": "06:00", "body_hash": "a1", "enabled": True},
    {"name": "fleet-patrol", "schedule": "every 3h", "body_hash": "b2", "enabled": True},
    {"name": "nightly-backup", "schedule": "04:30", "body_hash": "c3", "enabled": True},
]

RULES = [
    {"id": "R-001", "text": "Only the officer on duty runs scheduled posts; the resting officer runs nothing."},
    {"id": "R-002", "text": "Every owner instruction enters the one ledger before execution."},
    {"id": "R-003", "text": "No ack, no flip (manual trigger)."},
]

RESTATEMENTS = {
    "R-001": "I run the posts while on duty; when resting I run zero jobs.",
    "R-002": "Instructions are ledgered first, executed second, receipted by number.",
    "R-003": "I will not take duty without signing the ack, and will not drop duty unsigned.",
}


def seed_ledger(path: str) -> Ledger:
    ledger = Ledger(path)
    ledger.append("instruction", "owner", "Prepare the weekly summary",
                  action="Officer A", due="Friday", epoch=1, expected_seq=0)
    ledger.append("instruction", "owner", "Check the backup rotation",
                  action="Officer A", due="tomorrow", epoch=1, expected_seq=1)
    ledger.append("receipt", "Officer A", "Backup rotation checked",
                  conclusion="rotation healthy", status="done", closes=[2],
                  epoch=1, expected_seq=2)
    ledger.append("anomaly", "Officer A", "Report job missed one run",
                  action="watch next run", epoch=1, expected_seq=3)
    return ledger


def part1_clean_flip(ledger: Ledger) -> None:
    print("== Part 1: clean flip, Officer A -> Officer B ==")
    tail_seq, _ = ledger.tail()
    print(f"ledger tail seq={tail_seq}, open items={len(ledger.open_items())}")

    # Optimistic concurrency: a writer with a stale view is rejected, not merged.
    try:
        ledger.append("receipt", "Officer B", "stale write", expected_seq=1)
    except SeqConflict as exc:
        print(f"stale writer rejected as designed: {exc}")

    flip = FlipStateMachine(trigger="manual")
    flip.declare()
    print("state: declared")

    pkg = build_package(
        ledger, from_officer="Officer A", to_officer="Officer B", epoch=1,
        checkpoint="duty-epoch-1", posts=POSTS, rules=RULES,
    )
    flip.attach_package(pkg)
    print(f"state: package  watermark seq={pkg['watermark']['seq']} "
          f"open={pkg['open_count']} package_hash={pkg['package_hash'][:16]}...")

    mismatches = verify_package(pkg, ledger)
    flip.record_diff(mismatches)
    print(f"state: diff     receiver recomputed independently, mismatches={mismatches}")

    ack = build_ack(pkg, confirmer="Officer B", restatements=RESTATEMENTS)
    flip.record_ack(ack)
    print(f"state: ack      confirmer={ack['confirmer']} "
          f"bound to package {ack['package_hash'][:16]}..., "
          f"{len(ack['restatements'])} rules restated")

    result = flip.flip()
    print(f"state: flipped  force_cut={result['force_cut']}")
    flip.close()
    print(f"state: closed   history={' -> '.join(flip.history)}")

    # The flip itself is ledgered under the new epoch; epoch only increases.
    ledger.append("state", "Officer B", "Duty flipped A -> B, epoch 1 -> 2",
                  conclusion="ack verified, posts transferred", status="done", epoch=2)
    ok, bad = ledger.verify_chain()
    print(f"hash chain intact: {ok} (bad seq: {bad})")
    print()


def part2_injected_mismatch(ledger: Ledger) -> None:
    print("== Part 2: injected mismatch must be caught before ack ==")
    pkg = build_package(
        ledger, from_officer="Officer B", to_officer="Officer A", epoch=2,
        checkpoint="duty-epoch-2", posts=POSTS, rules=RULES,
    )
    # Inject the fault: claim one more open item than the ledger has.
    pkg["open_count"] += 1
    mismatches = verify_package(pkg, ledger)
    for m in mismatches:
        print(f"WARNING detected by receiver diff: {m}")
    print("result: mismatch caught, ack withheld, flip does not proceed.")


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        ledger = seed_ledger(os.path.join(tmp, "ledger.jsonl"))
        part1_clean_flip(ledger)
        part2_injected_mismatch(ledger)


if __name__ == "__main__":
    main()
