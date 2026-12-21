"""Flip state machine: declared -> package -> diff -> ack -> flipped -> closed.

The ack-before-flip ordering is the skeleton of the whole scheme: it is what
stops an outgoing officer from dropping the work and walking away. The guard
depends on the trigger type, because the two triggers fail differently:

- Manual trigger (owner order / officer declaration): strict. No ack, no
  flip. The outgoing officer keeps responsibility; on timeout, escalate to
  the owner.
- Quota trigger (outgoing officer about to exhaust its budget): the outgoing
  side may be unable to act at all, so strict ack-first can deadlock. The ack
  wait is capped (default 15 minutes); after that a force-cut is allowed,
  epoch increments, and the flip is marked ``pending_reconciliation``. The
  receiver must ack/reconcile against the frozen package afterwards (target:
  within 2 hours). Force-cut is not absolution -- the watermark was frozen at
  trigger time, so after-the-fact reconciliation has a fixed reference.
- Both-tight exit: if the receiver is also near its quota ceiling, do not
  auto-flip at all; escalate to the owner. (Checked by the caller before
  declaring; see docs/design.md.)

Epoch only ever increases. A rollback is not an undo: it is a fresh flip in
the reverse direction through the same state machine, epoch + 1 again.
"""

from __future__ import annotations

import time
from typing import Any, Optional

from .ack import verify_ack

STATES = ("declared", "package", "diff", "ack", "flipped", "closed")


class FlipRejected(Exception):
    """Raised when a state transition guard refuses the flip."""


class FlipStateMachine:
    def __init__(
        self,
        *,
        trigger: str = "manual",
        ack_timeout_s: float = 15 * 60,
        clock=time.monotonic,
    ) -> None:
        if trigger not in ("manual", "quota"):
            raise ValueError(f"unknown trigger: {trigger!r}")
        self.trigger = trigger
        self.ack_timeout_s = ack_timeout_s
        self._clock = clock
        self.state: Optional[str] = None
        self.declared_at: Optional[float] = None
        self.package: Optional[dict[str, Any]] = None
        self.diff_mismatches: Optional[list[str]] = None
        self.ack: Optional[dict[str, Any]] = None
        self.pending_reconciliation = False
        self.history: list[str] = []

    # -- transitions -------------------------------------------------------
    def _enter(self, state: str) -> None:
        self.state = state
        self.history.append(state)

    def _require(self, *states: str) -> None:
        if self.state not in states:
            raise FlipRejected(f"cannot do this from state {self.state!r}; need one of {states}")

    def declare(self) -> None:
        self._require(None)
        self.declared_at = self._clock()
        self._enter("declared")

    def attach_package(self, pkg: dict[str, Any]) -> None:
        self._require("declared")
        self.package = pkg
        self._enter("package")

    def record_diff(self, mismatches: list[str]) -> None:
        """Record the receiver's independent diff. Mismatches must be resolved
        (or explicitly carried as open warnings) before ack -- see design doc;
        the machine records them, the officers own the judgement."""
        self._require("package")
        self.diff_mismatches = list(mismatches)
        self._enter("diff")

    def record_ack(self, ack: dict[str, Any], *, changed_rule_ids=None) -> None:
        self._require("diff", "flipped")  # "flipped" = late ack after force-cut
        assert self.package is not None
        errors = verify_ack(ack, self.package, changed_rule_ids=changed_rule_ids)
        if errors:
            raise FlipRejected("invalid ack: " + "; ".join(errors))
        self.ack = ack
        if self.state == "diff":
            self._enter("ack")
        else:
            self.pending_reconciliation = False

    def flip(self) -> dict[str, Any]:
        """Perform the flip if the guards allow it.

        Manual trigger: only from state "ack".
        Quota trigger: from "ack", or from "diff" once the ack timeout has
        elapsed (force-cut, marked pending reconciliation).
        """
        if self.state == "ack":
            self._enter("flipped")
            return {"force_cut": False, "pending_reconciliation": False}
        if self.state == "diff" and self.trigger == "quota":
            assert self.declared_at is not None
            waited = self._clock() - self.declared_at
            if waited >= self.ack_timeout_s:
                self.pending_reconciliation = True
                self._enter("flipped")
                return {"force_cut": True, "pending_reconciliation": True}
            raise FlipRejected(
                f"quota flip: ack wait {waited:.0f}s < timeout {self.ack_timeout_s:.0f}s; "
                "no ack, no flip yet"
            )
        raise FlipRejected(
            f"no ack, no flip (state={self.state!r}, trigger={self.trigger!r})"
        )

    def close(self) -> None:
        self._require("flipped")
        if self.pending_reconciliation:
            raise FlipRejected(
                "force-cut flip cannot close before the receiver acks and "
                "reconciles against the frozen package"
            )
        self._enter("closed")
