"""
Seeds the DB with the reference data from the assignment PDF.
Run:  python seed_data.py
"""
from app.db import get_connection, init_db

REFERENCE_SALES = [
    {"userId": "john_doe", "brand": "brand_1", "earning": 40},
]

if __name__ == "__main__":
    init_db(reset=True)
    conn = get_connection()
    for sale in REFERENCE_SALES:
        conn.execute(
            "INSERT OR IGNORE INTO users (id, name) VALUES (?, ?)",
            (sale["userId"], sale["userId"]),
        )
        conn.execute(
            "INSERT INTO sales (user_id, brand, earning) VALUES (?, ?, ?)",
            (sale["userId"], sale["brand"], sale["earning"]),
        )
    conn.commit()
    conn.close()
    print(f"Seeded {len(REFERENCE_SALES)} sale(s).")
