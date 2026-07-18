-- =====================================================================
-- USER PAYOUT MANAGEMENT SYSTEM — SCHEMA
-- =====================================================================

PRAGMA foreign_keys = ON;

-- ---------------------------------------------------------------------
-- users: the affiliate/creator earning payouts
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS users (
    id              TEXT PRIMARY KEY,          -- e.g. "john_doe"
    name            TEXT NOT NULL,
    email           TEXT UNIQUE,
    created_at      TEXT NOT NULL DEFAULT (datetime('now'))
);

-- ---------------------------------------------------------------------
-- sales: one row per affiliate sale/transaction
-- advance_status / final_status are explicit state machines so a job
-- can never double-process a sale (idempotency by design, not by luck).
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS sales (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id             TEXT NOT NULL REFERENCES users(id),
    brand               TEXT NOT NULL,
    earning             REAL NOT NULL CHECK (earning >= 0),

    status              TEXT NOT NULL CHECK (status IN ('pending','approved','rejected'))
                             DEFAULT 'pending',

    -- advance payout tracking
    advance_status      TEXT NOT NULL CHECK (advance_status IN ('NOT_PAID','PAID'))
                             DEFAULT 'NOT_PAID',
    advance_amount      REAL NOT NULL DEFAULT 0,
    advance_paid_at     TEXT,

    -- final reconciliation tracking
    final_status        TEXT NOT NULL CHECK (final_status IN ('NOT_RECONCILED','RECONCILED'))
                             DEFAULT 'NOT_RECONCILED',
    final_amount        REAL,                  -- signed: can be negative (clawback)
    reconciled_at       TEXT,

    created_at          TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_sales_user       ON sales(user_id);
CREATE INDEX IF NOT EXISTS idx_sales_status     ON sales(status);
CREATE INDEX IF NOT EXISTS idx_sales_advance    ON sales(advance_status);

-- ---------------------------------------------------------------------
-- wallet_transactions: append-only ledger. Source of truth for balance.
-- Never mutate a row here — every credit/debit is a new record.
-- This gives a full audit trail and makes balance = SUM(amount).
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS wallet_transactions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id         TEXT NOT NULL REFERENCES users(id),
    amount          REAL NOT NULL,             -- +credit / -debit
    type            TEXT NOT NULL CHECK (type IN (
                        'FINAL_ADJUSTMENT',     -- +/- reconciliation result credited to withdrawable balance
                        'WITHDRAWAL_DEBIT',     -- -  user withdraws from balance
                        'WITHDRAWAL_REVERSAL'   -- +  failed/cancelled/rejected withdrawal credited back
                     )),
    reference_type  TEXT,                      -- 'sale' | 'withdrawal'
    reference_id    INTEGER,
    balance_after   REAL NOT NULL,
    created_at      TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_wallet_user ON wallet_transactions(user_id);

-- ---------------------------------------------------------------------
-- payout_log: immutable audit trail of ADVANCE money actually
-- transferred out to the user (separate from the withdrawable-balance
-- ledger above, because advance money already left the system the
-- moment it was paid — it is not sitting in a balance waiting to be
-- withdrawn).
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS payout_log (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id         TEXT NOT NULL REFERENCES users(id),
    sale_id         INTEGER NOT NULL REFERENCES sales(id),
    amount          REAL NOT NULL,
    type            TEXT NOT NULL DEFAULT 'ADVANCE_PAYOUT',
    created_at      TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_payout_log_user ON payout_log(user_id);

-- ---------------------------------------------------------------------
-- withdrawals: explicit withdrawal requests, subject to 24h throttle
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS withdrawals (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id         TEXT NOT NULL REFERENCES users(id),
    amount          REAL NOT NULL CHECK (amount > 0),
    status          TEXT NOT NULL CHECK (status IN (
                        'INITIATED','SUCCESS','FAILED','CANCELLED','REJECTED'
                     )) DEFAULT 'INITIATED',
    requested_at    TEXT NOT NULL DEFAULT (datetime('now')),
    settled_at      TEXT
);

CREATE INDEX IF NOT EXISTS idx_withdrawals_user ON withdrawals(user_id);
