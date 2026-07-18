from flask import Blueprint, request, jsonify
from app.db import get_connection
from app.services import advance_payout_service, reconciliation_service, withdrawal_service
from app.services.reconciliation_service import ReconciliationError
from app.services.withdrawal_service import WithdrawalError
from app.services.wallet_service import get_balance

api = Blueprint("api", __name__)


# ---------------------------------------------------------------- users --
@api.route("/users", methods=["POST"])
def create_user():
    data = request.get_json(force=True)
    user_id = data.get("id")
    name = data.get("name", user_id)
    email = data.get("email")
    if not user_id:
        return jsonify(error="id is required"), 400

    conn = get_connection()
    try:
        conn.execute(
            "INSERT OR IGNORE INTO users (id, name, email) VALUES (?, ?, ?)",
            (user_id, name, email),
        )
        conn.commit()
        return jsonify(id=user_id, name=name, email=email), 201
    finally:
        conn.close()


@api.route("/users/<user_id>/wallet", methods=["GET"])
def get_wallet(user_id):
    conn = get_connection()
    try:
        balance = get_balance(conn, user_id)
        ledger = conn.execute(
            """SELECT id, amount, type, reference_type, reference_id,
                      balance_after, created_at
               FROM wallet_transactions WHERE user_id = ? ORDER BY id""",
            (user_id,),
        ).fetchall()
        return jsonify(
            user_id=user_id,
            balance=balance,
            ledger=[dict(row) for row in ledger],
        )
    finally:
        conn.close()


# ---------------------------------------------------------------- sales --
@api.route("/sales", methods=["POST"])
def create_sale():
    data = request.get_json(force=True)
    required = {"userId", "brand", "earning"}
    if not required.issubset(data):
        return jsonify(error=f"required fields: {sorted(required)}"), 400

    conn = get_connection()
    try:
        conn.execute(
            "INSERT OR IGNORE INTO users (id, name) VALUES (?, ?)",
            (data["userId"], data["userId"]),
        )
        cur = conn.execute(
            """INSERT INTO sales (user_id, brand, earning, status)
               VALUES (?, ?, ?, 'pending')""",
            (data["userId"], data["brand"], data["earning"]),
        )
        conn.commit()
        sale = conn.execute("SELECT * FROM sales WHERE id = ?", (cur.lastrowid,)).fetchone()
        return jsonify(dict(sale)), 201
    finally:
        conn.close()


@api.route("/sales", methods=["GET"])
def list_sales():
    user_id = request.args.get("userId")
    conn = get_connection()
    try:
        if user_id:
            rows = conn.execute(
                "SELECT * FROM sales WHERE user_id = ? ORDER BY id", (user_id,)
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM sales ORDER BY id").fetchall()
        return jsonify([dict(r) for r in rows])
    finally:
        conn.close()


@api.route("/sales/<int:sale_id>/reconcile", methods=["POST"])
def reconcile_sale(sale_id):
    data = request.get_json(force=True)
    new_status = data.get("status")
    try:
        result = reconciliation_service.reconcile_sale(sale_id, new_status)
        return jsonify(result)
    except ReconciliationError as e:
        return jsonify(error=str(e)), 400


# ---------------------------------------------------------- advance job --
@api.route("/jobs/advance-payout", methods=["POST"])
def trigger_advance_payout():
    data = request.get_json(silent=True) or {}
    result = advance_payout_service.run_advance_payout_job(user_id=data.get("userId"))
    return jsonify(result)


# ---------------------------------------------------------- withdrawals --
@api.route("/withdrawals", methods=["POST"])
def create_withdrawal():
    data = request.get_json(force=True)
    user_id = data.get("userId")
    amount = data.get("amount")
    if not user_id or amount is None:
        return jsonify(error="userId and amount are required"), 400
    try:
        result = withdrawal_service.initiate_withdrawal(user_id, amount)
        return jsonify(result), 201
    except WithdrawalError as e:
        return jsonify(error=str(e)), 400


@api.route("/withdrawals/<int:withdrawal_id>/status", methods=["POST"])
def settle_withdrawal(withdrawal_id):
    data = request.get_json(force=True)
    new_status = data.get("status")
    try:
        result = withdrawal_service.update_withdrawal_status(withdrawal_id, new_status)
        return jsonify(result)
    except WithdrawalError as e:
        return jsonify(error=str(e)), 400


@api.route("/withdrawals", methods=["GET"])
def list_withdrawals():
    user_id = request.args.get("userId")
    conn = get_connection()
    try:
        if user_id:
            rows = conn.execute(
                "SELECT * FROM withdrawals WHERE user_id = ? ORDER BY id", (user_id,)
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM withdrawals ORDER BY id").fetchall()
        return jsonify([dict(r) for r in rows])
    finally:
        conn.close()
