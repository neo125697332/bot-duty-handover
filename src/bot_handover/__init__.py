"""bot-duty-handover: two long-running bots mutually hand over duty.

Core primitives: a neutral append-only ledger with a unique append entry,
expected-seq optimistic concurrency and a hash chain; a handover package
bound to a ledger watermark; an ack bound to the package hash with
rule-by-rule restatement; a guarded flip state machine; secretary stale
detection; scheduled-post registry reconciliation.
"""

from .ack import build_ack, verify_ack
from .health import AlertThrottle, stale_status
from .ledger import ChainBroken, Ledger, SeqConflict
from .package import build_package, verify_package
from .reconcile import diff_posts, has_drift
from .state import FlipRejected, FlipStateMachine

__all__ = [
    "AlertThrottle",
    "ChainBroken",
    "FlipRejected",
    "FlipStateMachine",
    "Ledger",
    "SeqConflict",
    "build_ack",
    "build_package",
    "diff_posts",
    "has_drift",
    "stale_status",
    "verify_ack",
    "verify_package",
]

__version__ = "0.1.0"
