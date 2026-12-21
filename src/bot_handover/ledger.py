"""Append-only ledger: the single source of truth for duty handover.

Design points (see docs/design.md):
- One unique append entry point. Every writer goes through :meth:`Ledger.append`;
  nobody writes the JSONL file directly.
- A file lock serializes appends across processes.
- ``expected_seq`` optimistic concurrency: the caller states the tail sequence
  number it last saw; if the ledger has moved since, the append is rejected
  instead of silently interleaving.
- Each row carries ``prev_hash``/``hash`` (sha256 over the canonical JSON of
  the row), forming a hash chain. This makes tampering *detectable*, not
  impossible -- wording matters.
- ``epoch`` is a fencing token that only ever increases, one step per flip.
"""

from __future__ import annotations

import datetime
import fcntl
import hashlib
import json
import os
from typing import Any, Iterable, Optional

GENESIS_HASH = "0" * 64

# Entry types. Keep the set small; new kinds are added by convention, not schema
# migration.
ENTRY_TYPES = ("instruction", "receipt", "decision", "anomaly", "state")


class SeqConflict(Exception):
    """Raised when expected_seq does not match the current ledger tail."""


class ChainBroken(Exception):
    """Raised when hash-chain verification fails."""


def canonical_json(obj: Any) -> str:
    """Deterministic JSON encoding used for every hash in this package."""
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def row_hash(row: dict[str, Any]) -> str:
    """Hash of a ledger row, excluding its own ``hash`` field."""
    body = {k: v for k, v in row.items() if k != "hash"}
    return sha256_hex(canonical_json(body))


class Ledger:
    """Append-only JSONL ledger with lock, expected-seq and hash chain."""

    def __init__(self, path: str) -> None:
        self.path = path
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        if not os.path.exists(path):
            open(path, "a", encoding="utf-8").close()

    # -- reading ---------------------------------------------------------
    def read_all(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        with open(self.path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    rows.append(json.loads(line))
        return rows

    def tail(self) -> tuple[int, str]:
        """Return (tail_seq, tail_hash); (0, GENESIS_HASH) for an empty ledger."""
        rows = self.read_all()
        if not rows:
            return 0, GENESIS_HASH
        last = rows[-1]
        return int(last["seq"]), str(last["hash"])

    # -- writing ---------------------------------------------------------
    def append(
        self,
        entry_type: str,
        actor: str,
        item: str,
        *,
        conclusion: str = "",
        evidence: str = "",
        action: str = "",
        due: str = "",
        status: str = "open",
        closes: Optional[Iterable[int]] = None,
        epoch: int = 1,
        expected_seq: Optional[int] = None,
        at: Optional[str] = None,
    ) -> dict[str, Any]:
        """Append one entry through the unique entry point.

        ``expected_seq`` is the tail seq the caller last observed. If given and
        the ledger tail has since moved, :class:`SeqConflict` is raised and
        nothing is written -- the caller must re-read and retry. This is what
        turns two racing writers into one ordered history.
        """
        if entry_type not in ENTRY_TYPES:
            raise ValueError(f"unknown entry type: {entry_type!r}")
        with open(self.path, "a+", encoding="utf-8") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            fh.seek(0)
            rows = [json.loads(line) for line in fh if line.strip()]
            tail_seq = int(rows[-1]["seq"]) if rows else 0
            tail_hash = str(rows[-1]["hash"]) if rows else GENESIS_HASH
            if expected_seq is not None and expected_seq != tail_seq:
                raise SeqConflict(
                    f"expected tail seq {expected_seq}, actual {tail_seq}; "
                    "re-read the ledger and retry"
                )
            row: dict[str, Any] = {
                "seq": tail_seq + 1,
                "at": at or datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
                "epoch": epoch,
                "type": entry_type,
                "actor": actor,
                "item": item,
                "conclusion": conclusion,
                "evidence": evidence,
                "action": action,
                "due": due,
                "status": status,
                "closes": sorted(closes) if closes else [],
                "prev_hash": tail_hash,
            }
            row["hash"] = row_hash(row)
            fh.seek(0, os.SEEK_END)
            fh.write(canonical_json(row) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
            return row

    # -- verification ------------------------------------------------------
    def verify_chain(self, rows: Optional[list[dict[str, Any]]] = None) -> tuple[bool, Optional[int]]:
        """Verify seq continuity and the hash chain.

        Returns (True, None) when intact, else (False, first_bad_seq).
        """
        rows = self.read_all() if rows is None else rows
        prev_hash = GENESIS_HASH
        for expected, row in enumerate(rows, start=1):
            if int(row.get("seq", -1)) != expected:
                return False, expected
            if row.get("prev_hash") != prev_hash:
                return False, expected
            if row.get("hash") != row_hash(row):
                return False, expected
            prev_hash = str(row["hash"])
        return True, None

    def require_intact(self) -> None:
        ok, bad = self.verify_chain()
        if not ok:
            raise ChainBroken(f"hash chain broken at seq {bad}")

    # -- open items --------------------------------------------------------
    def open_items(self, upto_seq: Optional[int] = None) -> list[dict[str, Any]]:
        """Entries still open at ``upto_seq`` (default: tail).

        An entry is open when its status is "open" and no later entry lists
        its seq in ``closes``. Closing is itself an appended entry; rows are
        never edited or deleted.
        """
        rows = self.read_all()
        if upto_seq is not None:
            rows = [r for r in rows if int(r["seq"]) <= upto_seq]
        closed: set[int] = set()
        for row in rows:
            closed.update(int(s) for s in row.get("closes", []))
        return [
            r for r in rows
            if r.get("status") == "open" and int(r["seq"]) not in closed
        ]
