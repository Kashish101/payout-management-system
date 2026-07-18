"""
Run with:  python -m pytest tests/ -v
Each test gets a fresh in-memory-equivalent DB via the `app` fixture.
"""
import os
import sys
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app import create_app
from app.services import advance_payout_service, reconciliation_service, withdrawal_service
from app.services.reconciliation_service import ReconciliationError
from app.services.withdrawal_service import WithdrawalError
from app.services.wallet_service import get_balance
from app.db import get_connection


@pytest.fixture
def app():
    application = create_app(reset_db=True)
    yield application


def make_sale(conn, user_id, brand, earning):
    conn.execute("INSERT OR IGNORE INTO users (id, name) VALUES (?, ?)", (user_id, user_id))
    cur = conn.execute(
        "INSERT INTO sales (user_id, brand, earning) VALUES (?, ?, ?)",
        (user_id, brand, earning),
    )
    conn.commit()
    return cur.lastrowid


# --------------------------------------------------------------------- #
# Reproduces the exact worked example from the assignment PDF:
#   3 pending sales of ₹40 each -> advance = ₹4 each (10%)
#   reconcile: rejected, approved, approved
#   expected final payout = -4 + 36 + 36 = 68
# --------------------------------------------------------------------- #
def test_assignment_worked_example(app):
    conn = get_connection()
    sale_ids = [make_sale(conn, "john_doe", "brand_1", 40) for _ in range(3)]
    conn.close()

    job_result = advance_payout_service.run_advance_payout_job()
    assert job_result["sales_paid"] == 3
    for detail in job_result["details"]:
        assert detail["advance_amount"] == 4.0

    r1 = reconciliation_service.reconcile_sale(sale_ids[0], "rejected")
    assert r1["final_amount"] == -4.0

    r2 = reconciliation_service.reconcile_sale(sale_ids[1], "approved")
    assert r2["final_amount"] == 36.0

    r3 = reconciliation_service.reconcile_sale(sale_ids[2], "approved")
    assert r3["final_amount"] == 36.0

    conn = get_connection()
    balance = get_balance(conn, "john_doe")
    conn.close()
    assert balance == 68.0


def test_advance_payout_is_idempotent(app):
    conn = get_connection()
    sale_id = make_sale(conn, "alice", "brand_2", 100)
    conn.close()

    first = advance_payout_service.run_advance_payout_job()
    assert first["sales_paid"] == 1

    # Running the job again must NOT pay the same sale twice
    second = advance_payout_service.run_advance_payout_job()
    assert second["sales_paid"] == 0

    conn = get_connection()
    sale = conn.execute("SELECT * FROM sales WHERE id = ?", (sale_id,)).fetchone()
    conn.close()
    assert sale["advance_amount"] == 10.0


def test_cannot_reconcile_same_sale_twice(app):
    conn = get_connection()
    sale_id = make_sale(conn, "bob", "brand_1", 50)
    conn.close()
    advance_payout_service.run_advance_payout_job()

    reconciliation_service.reconcile_sale(sale_id, "approved")
    with pytest.raises(ReconciliationError):
        reconciliation_service.reconcile_sale(sale_id, "rejected")


def test_withdrawal_24h_restriction(app):
    conn = get_connection()
    sale_id = make_sale(conn, "carol", "brand_3", 100)
    conn.close()
    advance_payout_service.run_advance_payout_job()
    reconciliation_service.reconcile_sale(sale_id, "approved")  # balance = 90

    w1 = withdrawal_service.initiate_withdrawal("carol", 50)
    withdrawal_service.update_withdrawal_status(w1["withdrawal_id"], "SUCCESS")

    # second withdrawal within 24h must be blocked
    with pytest.raises(WithdrawalError):
        withdrawal_service.initiate_withdrawal("carol", 10)


def test_failed_withdrawal_credits_back_and_allows_retry(app):
    """Question 2: Failed Payout Recovery"""
    conn = get_connection()
    sale_id = make_sale(conn, "dave", "brand_1", 200)
    conn.close()
    advance_payout_service.run_advance_payout_job()
    reconciliation_service.reconcile_sale(sale_id, "approved")  # balance = 180

    w1 = withdrawal_service.initiate_withdrawal("dave", 100)
    conn = get_connection()
    balance_after_debit = get_balance(conn, "dave")
    conn.close()
    assert balance_after_debit == 80.0  # 180 - 100, earmarked immediately

    # payout fails
    result = withdrawal_service.update_withdrawal_status(w1["withdrawal_id"], "FAILED")
    assert result["wallet_balance_after"] == 180.0  # credited back

    # since no SUCCESS withdrawal has ever settled, user can withdraw again immediately
    w2 = withdrawal_service.initiate_withdrawal("dave", 100)
    assert w2["status"] == "INITIATED"


def test_insufficient_balance_rejected(app):
    conn = get_connection()
    make_sale(conn, "erin", "brand_1", 10)
    conn.close()
    with pytest.raises(WithdrawalError):
        withdrawal_service.initiate_withdrawal("erin", 1000)
