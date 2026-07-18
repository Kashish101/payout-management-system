"""
AdvancePayoutService
=====================
Runs the "advance payout" job: pays 10% of earnings for every eligible
pending sale, exactly once per sale, no matter how many times the job
is triggered.

Idempotency is enforced with a WHERE clause on advance_status='NOT_PAID'
combined with the global write lock — so re-running the job (cron
double-fire, retry after timeout, manual re-trigger) can never pay a
sale twice.
"""
from app.db import get_connection, WRITE_LOCK

ADVANCE_RATE = 0.10


def run_advance_payout_job(user_id: str = None) -> dict:
    """
    Pays 10% advance on every pending, not-yet-advanced sale.
    If user_id is given, scoped to that user; otherwise runs for all users.
    Returns a summary of what was paid.
    """
    with WRITE_LOCK:
        conn = get_connection()
        try:
            query = """
                SELECT id, user_id, earning FROM sales
                WHERE status = 'pending' AND advance_status = 'NOT_PAID'
            """
            params = ()
            if user_id:
                query += " AND user_id = ?"
                params = (user_id,)

            eligible_sales = conn.execute(query, params).fetchall()

            paid = []
            for sale in eligible_sales:
                advance_amount = round(sale["earning"] * ADVANCE_RATE, 2)

                # Mark the sale as paid FIRST (within the same transaction)
                # so a crash between these two writes still leaves the
                # sale correctly flagged as PAID once committed — we
                # commit both writes together, atomically.
                conn.execute(
                    """UPDATE sales
                       SET advance_status = 'PAID',
                           advance_amount = ?,
                           advance_paid_at = datetime('now')
                       WHERE id = ? AND advance_status = 'NOT_PAID'""",
                    (advance_amount, sale["id"]),
                )

                conn.execute(
                    """INSERT INTO payout_log (user_id, sale_id, amount, type)
                       VALUES (?, ?, ?, 'ADVANCE_PAYOUT')""",
                    (sale["user_id"], sale["id"], advance_amount),
                )

                paid.append({
                    "sale_id": sale["id"],
                    "user_id": sale["user_id"],
                    "earning": sale["earning"],
                    "advance_amount": advance_amount,
                })

            conn.commit()
            return {"sales_paid": len(paid), "details": paid}
        finally:
            conn.close()
