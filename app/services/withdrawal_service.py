"""
WithdrawalService
===================
Question 1, Rule 3 — a user may make only ONE withdrawal every 24 hours.
Question 2 — Failed Payout Recovery: if a withdrawal later comes back as
CANCELLED / REJECTED / FAILED, the amount is credited back to the
withdrawable balance and the user may withdraw again immediately.

Key design decision: the 24h cooldown is measured from the last
SUCCESSFUL withdrawal, not the last *attempted* one. If we throttled on
attempts, a failed transfer would unfairly lock the user out of their
own money for a full day. Since a failed/cancelled/rejected withdrawal
means the money never actually left the system, it shouldn't consume
the daily quota.
"""
from datetime import datetime, timedelta, timezone
from app.db import get_connection, WRITE_LOCK
from app.services.wallet_service import get_balance, credit_wallet

COOLDOWN = timedelta(hours=24)


class WithdrawalError(Exception):
    pass


def initiate_withdrawal(user_id: str, amount: float) -> dict:
    if amount <= 0:
        raise WithdrawalError("Withdrawal amount must be positive")

    with WRITE_LOCK:
        conn = get_connection()
        try:
            balance = get_balance(conn, user_id)
            if amount > balance:
                raise WithdrawalError(
                    f"Insufficient balance: requested {amount}, available {balance}"
                )

            last_success = conn.execute(
                """SELECT settled_at FROM withdrawals
                   WHERE user_id = ? AND status = 'SUCCESS'
                   ORDER BY settled_at DESC LIMIT 1""",
                (user_id,),
            ).fetchone()

            if last_success and last_success["settled_at"]:
                last_time = datetime.fromisoformat(last_success["settled_at"]).replace(tzinfo=timezone.utc)
                elapsed = datetime.now(timezone.utc) - last_time
                if elapsed < COOLDOWN:
                    remaining = COOLDOWN - elapsed
                    raise WithdrawalError(
                        f"Only one withdrawal allowed every 24 hours. "
                        f"Try again in {remaining}."
                    )

            # Debit immediately on initiation — funds are earmarked/locked
            # for this withdrawal so they can't be double-spent by a
            # second concurrent request.
            new_balance = credit_wallet(
                conn, user_id, -amount, "WITHDRAWAL_DEBIT",
                reference_type="withdrawal", reference_id=None,
            )

            cur = conn.execute(
                """INSERT INTO withdrawals (user_id, amount, status)
                   VALUES (?, ?, 'INITIATED')""",
                (user_id, amount),
            )
            withdrawal_id = cur.lastrowid

            # backfill the ledger reference_id now that we have it
            conn.execute(
                """UPDATE wallet_transactions SET reference_id = ?
                   WHERE user_id = ? AND type = 'WITHDRAWAL_DEBIT'
                     AND reference_id IS NULL""",
                (withdrawal_id, user_id),
            )

            conn.commit()
            return {
                "withdrawal_id": withdrawal_id,
                "user_id": user_id,
                "amount": amount,
                "status": "INITIATED",
                "wallet_balance_after": new_balance,
            }
        finally:
            conn.close()


def update_withdrawal_status(withdrawal_id: int, new_status: str) -> dict:
    """
    Settle a withdrawal. Called by whatever confirms the real money
    movement (payment gateway webhook, bank confirmation job, admin
    action, etc).
      SUCCESS              -> starts the 24h cooldown clock
      FAILED / CANCELLED /
      REJECTED             -> credits the amount back (Question 2)
    """
    if new_status not in ("SUCCESS", "FAILED", "CANCELLED", "REJECTED"):
        raise WithdrawalError(f"Invalid status: {new_status}")

    with WRITE_LOCK:
        conn = get_connection()
        try:
            wd = conn.execute(
                "SELECT * FROM withdrawals WHERE id = ?", (withdrawal_id,)
            ).fetchone()
            if wd is None:
                raise WithdrawalError(f"Withdrawal {withdrawal_id} not found")
            if wd["status"] != "INITIATED":
                raise WithdrawalError(
                    f"Withdrawal {withdrawal_id} already settled as '{wd['status']}'"
                )

            conn.execute(
                """UPDATE withdrawals SET status = ?, settled_at = datetime('now')
                   WHERE id = ?""",
                (new_status, withdrawal_id),
            )

            new_balance = None
            if new_status in ("FAILED", "CANCELLED", "REJECTED"):
                # Credit the money back — Question 2 requirement.
                new_balance = credit_wallet(
                    conn, wd["user_id"], wd["amount"], "WITHDRAWAL_REVERSAL",
                    reference_type="withdrawal", reference_id=withdrawal_id,
                )

            conn.commit()
            return {
                "withdrawal_id": withdrawal_id,
                "user_id": wd["user_id"],
                "amount": wd["amount"],
                "status": new_status,
                "wallet_balance_after": (
                    new_balance if new_balance is not None else get_balance(conn, wd["user_id"])
                ),
            }
        finally:
            conn.close()
