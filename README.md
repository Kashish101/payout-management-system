# User Payout Management System — Low-Level Design

A system that manages affiliate sale payouts in two phases: an automatic
**10% advance payout** the moment a sale is created, and a **final payout**
once an admin reconciles the sale as `approved` or `rejected`. Includes
withdrawal handling with a 24-hour throttle and failed-payout recovery.

Built in **Python (Flask + SQLite)** to satisfy the JS/Python requirement.

---

## 1. Problem Recap

| Event | System behaviour |
|---|---|
| Sale created | Status = `pending` |
| Advance payout job runs | Pays 10% of earning, exactly once per sale, ever |
| Admin reconciles sale → `approved` | Final payout = `earning − advance_paid` |
| Admin reconciles sale → `rejected` | Final payout = `−advance_paid` (clawback) |
| User withdraws | Max 1 successful withdrawal per 24h |
| Withdrawal fails/cancelled/rejected | Amount credited back, user can retry immediately |

---

## 2. Entity-Relationship Diagram

```
┌──────────────┐        ┌──────────────────┐        ┌────────────────────┐
│    users     │1      *│      sales        │1      *│    payout_log       │
├──────────────┤◄───────┤───────────────────┤───────►├─────────────────────┤
│ id (PK)      │        │ id (PK)           │        │ id (PK)             │
│ name         │        │ user_id (FK)      │        │ user_id (FK)        │
│ email        │        │ brand             │        │ sale_id (FK)        │
│ created_at   │        │ earning           │        │ amount              │
└──────┬───────┘        │ status            │        │ type                │
       │                │ advance_status    │        │ created_at          │
       │1               │ advance_amount    │        └─────────────────────┘
       │                │ advance_paid_at   │
       │                │ final_status      │
       │                │ final_amount      │
       │                │ reconciled_at     │
       │                └───────────────────┘
       │
       │*               ┌────────────────────────┐
       ├────────────────┤   wallet_transactions   │   (append-only ledger)
       │                ├────────────────────────-┤
       │                │ id (PK)                 │
       │                │ user_id (FK)            │
       │                │ amount (+/-)            │
       │                │ type                    │
       │                │ reference_type/id       │
       │                │ balance_after           │
       │                │ created_at              │
       │                └────────────────────────-┘
       │
       │*               ┌────────────────────┐
       └────────────────┤    withdrawals      │
                         ├────────────────────┤
                         │ id (PK)             │
                         │ user_id (FK)        │
                         │ amount              │
                         │ status              │
                         │ requested_at        │
                         │ settled_at          │
                         └────────────────────┘
```

Full DDL: [`app/schema.sql`](app/schema.sql)

**Why an append-only ledger (`wallet_transactions`) instead of a single
`balance` column on `users`?**
- Balance is always `SUM(amount)` — it can never drift or be corrupted by a
  partial update.
- Every credit/debit is self-documenting and auditable (who, when, why).
- It's the standard pattern for anything involving money (see: double-entry
  bookkeeping, Stripe's balance transactions).

**Why is `payout_log` (advance payouts) separate from `wallet_transactions`
(withdrawable balance)?**
Advance payout money is transferred out to the user automatically — it's
already gone, not sitting in a withdrawable balance. Mixing it into the
same ledger as withdrawal flows would make "current withdrawable balance"
ambiguous. Keeping them separate makes each table's meaning unambiguous:
`payout_log` = audit trail of money already sent; `wallet_transactions` =
what the user currently has available to withdraw.

---

## 3. Class / Module Design

Python doesn't need classes for this (data classes would be overkill for a
CRUD+ledger service), so business logic is organized as **stateless service
modules**, each owning one responsibility — closer to a clean layered
architecture than a class hierarchy:

```
app/
├── db.py                          Connection + global write lock
├── schema.sql                     DDL
├── routes.py                      HTTP layer (thin — no business logic)
└── services/
    ├── wallet_service.py          get_balance(), credit_wallet()  — shared ledger primitive
    ├── advance_payout_service.py  run_advance_payout_job()        — Q1 Rule 1
    ├── reconciliation_service.py  reconcile_sale()                — Q1 Rule 2
    └── withdrawal_service.py      initiate_withdrawal(),
                                    update_withdrawal_status()      — Q1 Rule 3 + Q2
```

Equivalent class view, if modeled as classes (e.g. in the JS/TS version):

```
WalletService
  + getBalance(userId): number
  + creditWallet(userId, amount, type, ref): number

AdvancePayoutService (uses WalletService is NOT needed — advance is a
                       separate transfer, see §2)
  + runAdvancePayoutJob(userId?): {salesPaid, details[]}

ReconciliationService (uses WalletService)
  + reconcileSale(saleId, newStatus): {finalAmount, walletBalanceAfter}

WithdrawalService (uses WalletService)
  + initiateWithdrawal(userId, amount): {withdrawalId, status}
  + updateWithdrawalStatus(withdrawalId, status): {walletBalanceAfter}
```

Each service takes a DB connection and does its own read-check-write
under a single lock — see §5 for why.

---

## 4. API Reference

| Method | Endpoint | Purpose |
|---|---|---|
| POST | `/api/users` | Create a user |
| GET | `/api/users/:id/wallet` | Get withdrawable balance + full ledger |
| POST | `/api/sales` | Create a sale (`{userId, brand, earning}`) |
| GET | `/api/sales?userId=` | List sales |
| POST | `/api/jobs/advance-payout` | Trigger the advance payout job (optional `{userId}` to scope it) |
| POST | `/api/sales/:id/reconcile` | `{status: "approved"|"rejected"}` |
| POST | `/api/withdrawals` | `{userId, amount}` — initiate a withdrawal |
| POST | `/api/withdrawals/:id/status` | `{status: "SUCCESS"|"FAILED"|"CANCELLED"|"REJECTED"}` — settle it |
| GET | `/api/withdrawals?userId=` | List withdrawals |

Full request/response examples reproducing the assignment's worked
example are in [`tests/test_payout_system.py`](tests/test_payout_system.py).

---

## 5. Edge Cases & Failure Scenarios Handled

1. **Double advance payout** — job re-run, cron double-fire, or manual
   retrigger. Guarded by `advance_status` state (`NOT_PAID → PAID`),
   checked and written under the same lock/transaction. A sale can only
   transition once.
2. **Double reconciliation** — reconciling the same sale twice (e.g. two
   admins acting on stale data) is rejected once `final_status =
   RECONCILED` or `status != pending`.
3. **Withdrawal race condition** — two concurrent withdrawal requests for
   the same user could both read the same balance and both succeed,
   overdrawing the account. Prevented by debiting the balance
   *immediately at initiation* (not at settlement) under a global write
   lock, so the second request sees the reduced balance.
4. **Failed/cancelled/rejected payout (Question 2)** — credited back via
   a `WITHDRAWAL_REVERSAL` ledger entry. Money is never "lost" mid-flow.
5. **24h throttle should not punish failed attempts** — cooldown is
   measured from the last **successful** withdrawal's `settled_at`, not
   from the last attempt. A failed withdrawal doesn't burn the user's
   daily quota.
6. **Insufficient balance** — withdrawal request is rejected if it
   exceeds the current ledger-derived balance.
7. **Sale earning of 0 / negative** — `CHECK (earning >= 0)` at the DB
   level.
8. **Partial failure mid-job** — the advance payout job wraps all updates
   for a sale in one commit; if the process crashes before commit,
   nothing is applied for that sale and the next run picks it up
   naturally (idempotent by construction, not by a retry counter).
9. **Unknown/invalid status values** — validated against a `CHECK`
   constraint at the DB layer *and* in the service layer, so bad input
   fails loudly with a 400, not silently.

---

## 6. Concurrency Model & Trade-offs

This implementation uses a single in-process `threading.Lock` around all
write operations, with SQLite as storage. That's intentionally the
**simplest correct thing for an assignment/single-instance service** — it
guarantees no two write operations interleave.

**In a production, horizontally-scaled system**, this would not be
sufficient (the lock only works within one process). The correct
replacement:
- Move to Postgres/MySQL.
- Use `SELECT ... FOR UPDATE` on the user's wallet/sale row inside a real
  DB transaction instead of an app-level lock — lets the database do
  what it's good at.
- Or, if very high throughput per user is expected, use a per-user
  distributed lock (Redis) or route all writes for a given user to a
  single queue/worker (sharding by `user_id`) to avoid contention.

**Why SQLite instead of Postgres for this submission?** Zero external
dependencies to run the demo — `python main.py` just works. The service
layer doesn't assume anything SQLite-specific beyond the connection
object, so swapping to Postgres is a `db.py` change, not a rewrite.

**Why debit-on-initiate instead of debit-on-settle for withdrawals?**
If we debited only on `SUCCESS`, two concurrent `initiate_withdrawal`
calls could both read the same balance and both pass the "sufficient
funds" check before either settles — an overdraw. Debiting immediately
(and crediting back on failure) closes that window, at the cost of
temporarily locking funds for withdrawals that are still in flight —
an accepted trade-off since Question 2 already requires the reversal
path to exist anyway.

---

## 7. Running It

```bash
pip install -r requirements.txt
python main.py                      # serves on http://localhost:5000
python -m pytest tests/ -v          # 6 tests, incl. the PDF's worked example (₹68)
```

Quick manual check against the assignment's example:

```bash
curl -X POST localhost:5000/api/sales -H "Content-Type: application/json" \
  -d '{"userId":"john_doe","brand":"brand_1","earning":40}'
# repeat 3x, then:
curl -X POST localhost:5000/api/jobs/advance-payout
curl -X POST localhost:5000/api/sales/1/reconcile -d '{"status":"rejected"}' -H "Content-Type: application/json"
curl -X POST localhost:5000/api/sales/2/reconcile -d '{"status":"approved"}' -H "Content-Type: application/json"
curl -X POST localhost:5000/api/sales/3/reconcile -d '{"status":"approved"}' -H "Content-Type: application/json"
curl localhost:5000/api/users/john_doe/wallet
# -> balance: 68.0  ✅ matches the PDF
```

---

## 8. What I'd Add With More Time

- JWT-based auth + role separation (admin-only reconciliation endpoint).
- Pagination on ledger/sales list endpoints.
- Webhook signature verification for `withdrawals/:id/status` (currently
  trusts the caller — fine for an assignment, not for a real payment
  gateway callback).
- Postgres migration + `SELECT FOR UPDATE` for true multi-instance safety.
- OpenAPI/Swagger spec generated from the Flask routes.
