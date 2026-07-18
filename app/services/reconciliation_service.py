"""
ReconciliationService
=======================
Admin marks a pending sale as 'approved' or 'rejected'. On reconciliation
we compute the final payout for that sale, accounting for any advance
already paid, and credit/debit the result to the user's withdrawable
wallet balance via an append-only ledger entry.

    Approved sale:  final = earning - advance_paid        (>= 0, usually)
    Rejected sale:  final = -advance_paid                  (clawback)

A sale can only be reconciled once (final_status guard), so re-calling
this endpoint for the same sale is a no-op / explicit error rather than
silently double-crediting the wallet.
"""
from app.db import get_connection, WRITE_LOCK
from app.services.wallet_service import credit_wallet


class ReconciliationError(Exception):
    pass


def reconcile_sale(sale_id: int, new_status: str) -> dict:
    if new_status not in ("approved", "rejected"):
        raise ReconciliationError("new_status must be 'approved' or 'rejected'")

    with WRITE_LOCK:
        conn = get_connection()
        try:
            sale = conn.execute("SELECT * FROM sales WHERE id = ?", (sale_id,)).fetchone()
            if sale is None:
                raise ReconciliationError(f"Sale {sale_id} not found")
            if sale["status"] != "pending":
                raise ReconciliationError(
                    f"Sale {sale_id} is already '{sale['status']}' — cannot reconcile again"
                )
            if sale["final_status"] == "RECONCILED":
                raise ReconciliationError(f"Sale {sale_id} was already reconciled")

            advance_paid = sale["advance_amount"] or 0

            if new_status == "approved":
                final_amount = round(sale["earning"] - advance_paid, 2)
            else:  # rejected
                final_amount = round(-advance_paid, 2)

            conn.execute(
                """UPDATE sales
                   SET status = ?, final_status = 'RECONCILED',
                       final_amount = ?, reconciled_at = datetime('now')
                   WHERE id = ?""",
                (new_status, final_amount, sale_id),
            )

            new_balance = credit_wallet(
                conn,
                user_id=sale["user_id"],
                amount=final_amount,
                txn_type="FINAL_ADJUSTMENT",
                reference_type="sale",
                reference_id=sale_id,
            )

            conn.commit()
            return {
                "sale_id": sale_id,
                "user_id": sale["user_id"],
                "new_status": new_status,
                "earning": sale["earning"],
                "advance_paid": advance_paid,
                "final_amount": final_amount,
                "wallet_balance_after": new_balance,
            }
        finally:
            conn.close()
