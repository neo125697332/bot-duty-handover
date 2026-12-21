# bot-duty-handover

**两个长期运行的 bot 如何相互移交当值职责——一套已在真实运行中验证过的方案与参考实现。**

## 问题

你有两个长期运行的 agent（bot）：一个当值干活，一个休息。它们各有自己的会话、记忆和额度，
轮流当值时必须把「正在办的事、定下来的规则、定时任务」完整交到对方手里。

主流 agent 框架的 handoff 都是**同一进程内**把对话转给另一个 agent；没有哪个主流产品解决
**两个相互独立、长期运行的 agent 轮换当值**这个问题。朴素做法（发一份交接文档、对方回一句
「收到」）在实践中反复失败：

- 交接方忘了自己正在办的任务，接收方不知道；
- 一方任内定下的规则，另一方不认、也不执行；
- 任内新增的定时任务对方看不见，翻转后双跑或漏跑；
- 群聊里说过的话没人记账，事后无从对账；
- 「交接完成」只是说了，没有任何可验证的证据。

本项目把移交变成一个**可验证的协议**：中立账本定序、交接包绑水位与哈希、接收方独立复算
diff、ack 绑定包哈希并逐条复述规则、状态机保证「未 ack 不翻转」。

## 架构

```mermaid
flowchart LR
    Owner[Owner] -->|instruction| Group[Shared group chat]
    A[Officer A<br/>on duty] -->|append via unique entry| Ledger[(Append-only ledger<br/>hash chain + epoch)]
    B[Officer B<br/>resting, runs nothing] -->|append via unique entry| Ledger
    Secretary[Secretary bot<br/>archive-first] -->|archive every message| Inbox[(Inbox)]
    Secretary -->|register numbered entries| Ledger
    Secretary -->|stale alarm| Group
    A -->|handover package<br/>watermark + hash| B
    B -->|independent diff| Ledger
    B -->|ack: package hash +<br/>rule-by-rule restatement| A
    A -->|disable posts, evidence| Posts[Scheduled posts]
    B -->|enable same post set| Posts
```

核心原语（借自成熟系统的零件，组装成轻量方案）：

| 原语 | 借鉴 | 本项目形态 |
|---|---|---|
| 中立账本单写者定序 | 事件溯源 / durable execution 的事件历史 | 唯一 append 入口 + 文件锁 + expected-seq 乐观并发 |
| 检查点 + 显式 ack | 图式 agent 框架的 checkpoint/resume | 包绑账本水位+哈希，ack 绑包哈希 |
| 结构化移交消息 | 多 agent 协议的 handoff 消息 | 包内含未决清单、岗注册表、规则清单及各自哈希 |
| 租约 + fencing | 分布式锁的 epoch/lease | epoch 只增不减，旧任痕迹账面曝光 + 群警告 |
| 幂等注册表 | 调度系统的 job registry | 岗注册表 JSON + 每日对账四类漂移警告 |

## 快速开始

纯标准库 Python 3.10+，无需安装：

```bash
python3 examples/simulate_flip.py        # 端到端演示：完整翻转 + 注入不一致检出
python3 -m unittest discover -s tests -v # 单元测试
```

作为库使用（先 `pip install -e .`，或把 `src` 加入 `PYTHONPATH`）：

```python
from bot_handover import Ledger, build_package, verify_package, build_ack, FlipStateMachine

ledger = Ledger("ledger.jsonl")
ledger.append("instruction", "owner", "Prepare the weekly summary", expected_seq=0)

pkg = build_package(ledger, from_officer="Officer A", to_officer="Officer B",
                    epoch=1, checkpoint="duty-epoch-1", posts=posts, rules=rules)
assert verify_package(pkg, ledger) == []          # receiver recomputes, never trusts
ack = build_ack(pkg, confirmer="Officer B", restatements={...})  # rules restated
```

完整方案见 [docs/design.md](docs/design.md)。

## 真实运行证据（匿名化）

这套机制不是纸面设计，它在真实的双 bot 轮值中跑过：

- 两次真实全自动翻转（A→B、B→A）分别用时 **5.18 分钟**与 **4.68 分钟**完成
  （申报→包→diff→ack→翻转→闭环），远在 45 分钟 SLA 内；
- 每次翻转转移 **14 个定时岗**：旧任逐个停用并验证 next-run 为空，新任启用并验证
  next-run，休息方零跑；
- 一次翻转中 **123 条未决事项**逐条对账，**零账外项**——包里没有账本之外的东西；
- 演练与真实翻转中**故意注入包账不一致**（未决数 +1），接收方独立复算当场检出并
  发出警告，ack 扣住不签；
- ack 包含**核心规则逐条复述**（17 条），不是一句「收到」。

## 诚实边界

- **额度触发的全自动翻转需要先验实的额度读数。** 读数通道未经双边对账验实之前，
  90% 阈值只报警 + 人工确认，不自动强切；读数过期禁止盲切。两边都 ≥90% 时不自动切，
  报 owner 裁决。
- **ack 死锁有明确出口**：人工触发严格 ack 前置、未 ack 不翻；额度触发 ack 等待上限
  15 分钟，超时强切并标注「待对账」，接收方事后对冻结包补 ack 对账。
- **哈希链只称「篡改可检测」，不称防篡改。** epoch fencing 挡不住绕过账本的直接调用；
  现实防线是岗停用证据 + 账面曝光 + 群警告三层。
- **书记是单点。** 靠心跳/停更报警/接管时序兜底，不假装高可用；账本所在机器宕机时
  两官落本地队列，恢复后按序补入并标注补记。
- 本仓库是协议与参考实现，不含任何具体平台的 bot 接入代码；把账本、书记、岗注册表
  接到你的消息平台与调度器上，是采用方的工作。

## License

MIT，见 [LICENSE](LICENSE)。

---

# English summary

**How two long-running bots hand duty to each other — a scheme and reference
implementation proven in real operation.**

Mainstream agent frameworks hand off *within one process*. None of them solve
two independent, long-running agents rotating duty: open work, rules set
during a tenure, and scheduled posts must move across intact, and "handover
done" must be verifiable rather than asserted. Naive handover notes fail in
practice: tasks get forgotten, rules set by one officer are not recognized by
the other, posts added in a tenure are invisible to the peer, and chat
agreements leave no auditable record.

This project turns handover into a verifiable protocol:

- a neutral append-only ledger with a unique append entry point, file lock,
  `expected_seq` optimistic concurrency, sha256 hash chain and a monotonic
  epoch fencing token;
- a handover package bound to a ledger watermark (seq + tail hash) carrying
  the open-items list, the scheduled-post registry and the numbered rule
  list, each hashed;
- receiver-side independent diff — the receiver recomputes everything from
  the ledger and warns on any mismatch, including deliberately injected ones;
- an ack bound to the package hash with rule-by-rule restatement (signing a
  hash is ceremony; restating the rules proves they were read);
- a guarded state machine `declared → package → diff → ack → flipped →
  closed`: manual triggers never flip without ack; quota triggers cap the
  ack wait (15 min) and then force-cut marked pending-reconciliation;
- a secretary bot that archives every group message before any filtering,
  registers numbered entries, and alarms on archive staleness (>6h while the
  ledger moves, >24h unconditionally, 6h throttle) — an empty inbox is not
  health;
- post-registry reconciliation so posts added in a tenure are visible to the
  peer, and flip-time stop evidence (next-run empty) instead of claims.

Real-run evidence (anonymized): two real automated flips completed in
**5.18 and 4.68 minutes**, transferring **14 scheduled posts** each time;
**123 open items** reconciled with **zero off-ledger items**; an injected
package/ledger inconsistency was detected and warned on before ack; acks
carried **17 core rules restated item by item**.

Honest limits: quota-triggered auto-flip requires a verified quota reading
(dual-reported and reconciled) — before that, thresholds only alarm;
the hash chain makes tampering *detectable*, not impossible; the secretary
is a single point mitigated by heartbeat, stale alarm and takeover procedure,
not by pretending to be highly available.

Quickstart: `python3 examples/simulate_flip.py` and
`python3 -m unittest discover -s tests -v`. Pure stdlib, Python 3.10+.
Full design: [docs/design.md](docs/design.md). MIT licensed.
