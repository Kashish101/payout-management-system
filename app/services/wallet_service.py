"""
WalletService
==============
Thin shared helper around the append-only wallet_transactions ledger.
Balance is always derived as SUM(amount), never stored/mutated directly,
so it can never drift out of sync with its own history.
"""


def get_balance(conn, user_id: str) -> float:
    row = conn.execute(
        "SELECT COALESCE(SUM(amount), 0) AS bal FROM wallet_transactions WHERE user_id = ?",
        (user_id,),
    ).fetchone()
    return round(row["bal"], 2)


def credit_wallet(conn, user_id: str, amount: float, txn_type: str,
                   reference_type: str = None, reference_id: int = None) -> float:
    """
    Insert a ledger entry (amount may be positive or negative) and return
    the new balance. Caller is responsible for holding WRITE_LOCK and
    committing the transaction.
    """
    current = get_balance(conn, user_id)
    new_balance = round(current + amount, 2)

    conn.execute(
        """INSERT INTO wallet_transactions
           (user_id, amount, type, reference_type, reference_id, balance_after)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (user_id, amount, txn_type, reference_type, reference_id, new_balance),
    )
    return new_balance
