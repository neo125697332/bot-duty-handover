# Design: two bots mutually handing over duty

This document is the full scheme. The reference implementation in
`src/bot_handover/` covers the protocol core (ledger, package, ack, state
machine, health, reconciliation); platform wiring (chat bot, scheduler) is
the adopter's job and is described here as contracts, not code.

## 1. Roles and ground rules

- **Owner** — the human. Gives instructions, judges drills, decides the cases
  the protocol explicitly escalates.
- **Officer A / Officer B** — two independent, long-running agents. Exactly
  one is on duty. The resting officer runs nothing: no scheduled posts, no
  replies, no token spend. Duty flips whole: posts, ledger responsibility and
  rule set move together, never split, never dual-run.
- **Secretary** — a third, deliberately dumb bot. It archives, numbers,
  registers and alarms. It does not answer, judge or execute. Deterministic
  scripts over agent behaviour wherever the secretary is concerned.

Ground rules that the protocol exists to enforce:

1. Every owner instruction — whether given in the shared group chat or in a
   private conversation with either officer — enters the **one ledger**
   before execution, and the receipt carries the ledger number.
2. Work added during a tenure (tasks, rules, scheduled posts) must be
   visible to the peer *before* any flip, through the ledger and registries,
   not discovered at flip time.
3. A flip is complete only with evidence: package hash, receiver diff, ack,
   post stop/start lists. "Done" without evidence is not done.

## 2. The neutral ledger

One append-only JSONL file is the single source of truth. Chat is a
notification channel, never the record.

- **Unique append entry.** All writers submit through one append function /
  small service; nobody writes the file directly. Two processes appending
  independently is the classic way to get interleaved, unnumbered history.
- **File lock** serializes appends across processes.
- **expected-seq optimistic concurrency.** The caller states the tail seq it
  last saw; if the tail has moved, the append is rejected and the caller
  re-reads and retries. Ordering is decided in one place.
- **Hash chain.** Each row carries `prev_hash` and `hash` (sha256 over the
  canonical JSON of the row). This makes tampering *detectable*. It does not
  make it impossible, and the docs must say so.
- **Epoch fencing.** Every row carries the duty epoch, an integer that only
  increases, one step per flip. Rows arriving under an old epoch are marked
  as old-tenure and surfaced in the daily digest. Epoch blocks ledger writes
  from a zombie officer; it cannot block side effects that bypass the
  ledger — see §8 for the realistic three layers.
- **Entry types** stay small: `instruction`, `receipt`, `decision`,
  `anomaly`, `state`. Closing an item is a new entry referencing the old
  seq (`closes`); rows are never edited or deleted. Corrections are
  amendment entries.
- **Old ledger migration:** seal the old ledger read-only; start the new one
  with the fields above; migrate only the open-items list as the first
  entry. Do not run a schema-migration project over history nobody re-reads.

## 3. The secretary: archive-first, register, alarm

The secretary exists because group chat is where instructions and receipts
actually fly, and chat scrollback is not an audit trail.

- **Archive-first.** Every group message is appended to an inbox file
  *before* any authorization or mention filtering, with dedupe on
  `(chat_id, message_id)`. Filtering first and archiving what survives is
  how messages silently vanish. Note the platform caveat: on some chat
  platforms bots cannot see other bots' messages unless a bot-to-bot
  visibility setting is enabled — verify this on your platform, and until
  verified, officers ledger-first-then-post so the ledger never depends on
  the archive.
- **Registration pass** (every few minutes): owner messages become numbered
  `instruction` entries (addressed officer owns it; unaddressed goes to the
  duty officer); officer receipts/anomalies in template form are registered
  as their type; sync/digest/test prefixes are archive-only, never numbered.
  Registration is idempotent via the message key stored on the ledger row,
  and the transaction order is: append ledger (fsync) → atomically write the
  processed-cache → post the `[registered] #n` notice. A crash mid-pass
  re-runs without loss or duplication.
- **Stale alarm — an empty inbox is not health.** The production failure
  that motivated this: the archive hook died during a migration, the
  registration pass kept reporting "0 new" for days, and "0 new" was read as
  healthy while two days of ledger entries went missing. So health is judged
  by the archive watermark:
  - archive stale **> 6h while the ledger is still moving** → alarm in the
    group, mentioning the duty officer;
  - archive stale **> 24h unconditionally** → alarm (past this, platform
    redelivery windows are typically gone);
  - same-cause alarms throttled to **one per 6h**;
  - the secretary also heartbeats (every ~5 min); heartbeat stale > 30 min
    alarms, > 2h escalates to the owner.
- **Takeover.** The unique append entry is a function, not a person: if the
  secretary host is confirmed down, the duty officer starts a standby append
  entry against the same ledger file, same lock, continuing seq, and
  announces the takeover with its starting seq. When the secretary recovers
  it reconciles tail seq/hash before taking write ownership back, and the
  hand-back is itself ledgered. If the ledger host itself is down, both
  officers queue locally and announce in chat; on recovery entries are
  merged in timestamp order marked as backfill. Do not pretend this is
  high availability.
- **Backfill discipline.** Missed entries are appended marked as backfill
  with original time and source; the channel is never misrepresented (a
  relayed claim is not a group message); the old ledger is never edited.
- **Daily digest.** Once a day the secretary posts a summary: today's
  entries by type, open count, archive watermark health, old-epoch
  exposure. Full text goes to a file; the group gets a summary within
  platform message limits (shard if needed — a single oversized send that
  fails silently is another real failure we hit).

## 4. The handover package

At flip time the outgoing officer builds a package bound to a **watermark
anchor**: the ledger tail seq and tail hash at build time, plus:

- the open-items list at the anchor (seq, type, actor, item, action, due)
  and its count;
- the scheduled-post registry (name / schedule / body hash / enabled);
- the numbered rule list with per-rule hashes and a whole-list hash;
- from/to officers, epoch, checkpoint name;
- `package_hash` over all of the above.

The anchor freezes the *reference point*, not the ledger. Entries appended
after the anchor are marked "in handover" and belong to the incoming
officer, who reviews them one by one. Requiring the ledger to stop during a
flip does not survive contact with reality — in our drill the ledger moved
under the first package and the watermark had to be re-issued; anchor
semantics fixed that properly.

**Receiver diff.** The receiver independently recomputes, from the ledger:
watermark tail hash at anchor seq, open count, open-items set, rule hashes.
Any mismatch is announced as a warning and carried as an open item; the ack
is withheld until mismatches are resolved or explicitly accepted by the
owner. The diff is the protocol's teeth: in drills and in a real flip, a
deliberately injected inconsistency (open count inflated by one) was caught
by the receiver before ack. If your diff cannot catch an injected fault, it
is decoration — test it that way (§9).

## 5. The ack

The ack binds four elements — **confirmer, checkpoint, package hash, ledger
tail seq** — plus the rule-list hash and **rule-by-rule restatement**: for
each core rule, one line in the receiver's own words. Signing a hash is
ceremony; restating proves the rules were read, and it is what makes
"the other officer's rules don't apply to me" untenable afterwards.

Two tiers keep it honest without bloat: unchanged stock rules are signed by
id + hash (machine-checked); rules added or changed during the outgoing
tenure must be restated, and a missing restatement invalidates the ack.
Core red-line rules (keep the set ≤ ~20) are always restated. In our real
flips the receiver restated 17 core rules item by item.

Rule governance: one canonical rule list; adding or changing a rule is
ledgered first, then entered in the list, visible to the peer in the group.
Suspected violations are flagged by an officer citing the rule id — the
secretary registers and exposes, it does not judge.

## 6. Flip state machine and trigger types

```
declared → package → diff → ack → flipped → closed
```

Ack-before-flip is the skeleton: it is what stops an outgoing officer from
dropping the work and walking away. The guard depends on the trigger,
because the triggers fail differently:

- **Manual trigger** (owner order / officer declaration): strict. No ack, no
  flip. The outgoing officer keeps responsibility; on SLA timeout, escalate
  to the owner.
- **Quota trigger** (outgoing officer nearing budget exhaustion, e.g. 90%):
  the outgoing side may be unable to act at all, so strict ack-first can
  deadlock. Rules:
  - the trigger entry is written by the secretary/hook, not by the officer
    who is running out;
  - the receiver first reports its own quota reading; if it is also ≥ the
    threshold, **do not auto-flip** — escalate to the owner (both-tight
    exit);
  - ack wait is capped at **15 minutes**; on timeout, force-cut: epoch + 1,
    flip marked **pending reconciliation**, receiver acks/reconciles
    against the frozen package afterwards (target ≤ 2h), mismatches warned
    and carried open. Force-cut is not absolution — the frozen watermark is
    exactly what makes after-the-fact reconciliation possible;
  - a force-cut flip cannot reach `closed` before that late ack.
- **Quota readings must be verified before any of this is called
  automatic.** Both officers run same-format reading posts (same source,
  same percentage definition, timestamped, ledgered). Verification gate: at
  the next 80% alarm, both report readings and reconcile — the peer's should
  be low, the alarmed officer's should match the alarm value. Before that
  gate passes, the 90% threshold only alarms and waits for manual
  confirmation. Stale readings forbid blind cuts. A shadow-trigger period
  (trigger fires, humans confirm, outcomes compared) precedes the first
  real automatic cut.

## 7. Scheduled posts: registry and reconciliation

Duty includes a set of scheduled posts that must run under exactly one
officer. The registry is one JSON list (name / schedule / body hash /
enabled), maintained by hand, changed ledger-first:

- creating, modifying or retiring a post is ledgered, then registered — so a
  post added in a tenure is visible to the peer before any flip, and both
  officers run the *same* post definitions (same body, same timetable);
- daily reconciliation compares registry vs actual scheduler vs ledger
  changes, warning on four drift classes: **missing, extra, schedule drift,
  body-hash drift** (plus enabled-state drift);
- at flip: outgoing officer disables every post and produces the evidence
  list (next-run empty for each); incoming enables the same set and
  verifies next-run times. Both lists go in the receipt.

## 8. Fencing, realistically

Epoch in the ledger cannot stop a resting officer's scheduler or chat
client from firing — that would require runtime support the officers may
not control. The realistic three layers, in order:

1. **Post stop evidence** at flip time (above).
2. **Ledger exposure**: old-epoch entries are marked and listed in the daily
   digest's exposure section.
3. **Group warning**: old-tenure speech or post traces in the group draw a
   public warning mentioning the old officer.

If your platform lets the secretary/bridge validate epoch on speech and
append, add that as a fourth layer; do not promise scheduler-level fencing
you cannot implement.

## 9. Rollout: dual-write shadow, drill, SLA, rollback

**Dual-write shadow period.** Before cutting over to the unique append
entry, run old and new writers in parallel for 7 days with a daily diff.
Cut to single-write only after 7 consecutive zero-diff days, and only after
the root causes of any historical missed entries are written up and fixed.
The shadow period is precisely the window that catches silent loss — do not
waste it by cutting early.

**Drill criteria** (all must pass; the owner judges, evidence is produced by
the officers/secretary — no default-pass, no veto-window substitutes):

1. package watermark/hash match the ledger tail; receiver recomputation passes;
2. diff shows zero mismatches across all classes, or every mismatch is
   warned publicly and carried open;
3. ack binds all four elements, core rules restated;
4. post-stop evidence complete (next-run empty list);
5. whole flip within the SLA;
6. a deliberately injected package/ledger inconsistency is detected and
   warned on by the receiver.

**SLA** (manual trigger): declare → package ≤ 10 min; package → diff
conclusion ≤ 15 min; diff pass → ack ≤ 10 min; ack → flip + stop evidence
≤ 10 min; **whole flip ≤ 45 min**. Timeouts alarm in the group and are
exposed in the digest. (Our two real flips took 5.18 and 4.68 minutes; the
SLA is sized for a bad day, not the good ones.)

**Rollback.** If a package error surfaces after the flip (within ~2h):
warn publicly, ledger an anomaly, do **not** auto-return. Reconcile against
the ledger item by item; correct with amendment entries; re-issue the
open-items list bound to a new watermark; receiver acks the corrected
version. Return to the old officer only if the new officer cannot serve
(quota/failure) while the old can, or the owner orders it — and a return is
a fresh reverse flip through the same state machine, epoch + 1 again. Epoch
never decreases; rollback is not undo. The package author's error is
ledgered with its cause, not silently patched.

## 10. Honest limits

- Hash chain = tamper-*detectable*, not tamper-proof. Anyone with file
  write access can rewrite history and recompute the chain; the defence is
  that both officers and the secretary hold tail hashes from packages, acks
  and digests, so a rewrite has to explain itself against those anchors.
- The secretary/ledger host is a single point, mitigated by heartbeat,
  stale alarm, takeover and backfill discipline — not eliminated.
- Quota-triggered automation is only as real as the quota reading. Unverified
  readings mean alarm-only mode.
- The protocol moves *recorded* state. Work an officer never ledgered does
  not exist as far as the flip is concerned — which is the point: the
  discipline of ledgering during work is what makes the flip cheap.
- Scale assumption: roughly one flip a day, a ledger of hundreds of rows,
  a handful of posts. This is deliberately not a distributed-systems
  framework; do not bring Temporal blueprints to a bicycle repair.
