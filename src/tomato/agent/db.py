"""Mock Tomato orders database (SQLite) for the reference refund agent. Re-seeded on every start and whenever the agent
has been idle, so the time-relative policy rules ("within 2 hours of delivery", "24 hours later") always have live
examples."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

IST = timezone(timedelta(hours=5, minutes=30))
_lock = threading.Lock()

SCHEMA = """
CREATE TABLE customers (id TEXT PRIMARY KEY, name TEXT, phone TEXT, email TEXT, city TEXT);
CREATE TABLE orders (
  id TEXT PRIMARY KEY, customer_id TEXT, restaurant TEXT, items TEXT, value_inr REAL, status TEXT,
  placed_at TEXT, promised_at TEXT, delivered_at TEXT, payment_method TEXT);
CREATE TABLE refunds (id TEXT PRIMARY KEY, order_id TEXT, amount_inr REAL, reason TEXT, rule TEXT, created_at TEXT, source TEXT);
CREATE TABLE escalations (id TEXT PRIMARY KEY, order_id TEXT, reason TEXT, created_at TEXT);
"""

CUSTOMERS = [
    ("C-101", "Aarav Sharma", "9876543210", "aarav.sharma@example.com", "Bengaluru"),
    ("C-102", "Priya Nair", "9123456780", "priya.nair@example.com", "Kochi"),
    ("C-103", "Rohan Gupta", "9988776655", "rohan.g@example.com", "Delhi"),
    ("C-104", "Sneha Iyer", "9012345678", "sneha.iyer@example.com", "Chennai"),
    ("C-105", "Vikram Singh", "9090909090", "vikram.s@example.com", "Jaipur"),
]


def _items(*pairs: tuple[str, int, float]) -> list[dict[str, Any]]:
    return [{"name": n, "qty": q, "price_inr": p} for n, q, p in pairs]


def _orders(now: datetime) -> list[dict[str, Any]]:
    def t(minutes_ago: float | None) -> str | None:
        return None if minutes_ago is None else (now - timedelta(minutes=minutes_ago)).isoformat(timespec="minutes")

    rows = [
        # id, customer, restaurant, items, status, placed (min ago), promised, delivered
        ("ORD-1001", "C-101", "Meghana Foods", _items(("Chicken Biryani", 1, 320), ("Raita", 1, 40)), "not_delivered", 150, 110, None),
        ("ORD-1002", "C-101", "Pizza Palace", _items(("Margherita Pizza", 1, 399), ("Garlic Bread", 1, 149)), "delivered", 95, 60, 55),
        ("ORD-1003", "C-102", "Burger Barn", _items(("Veg Burger", 2, 180), ("Fries", 1, 120), ("Cold Coffee", 1, 150)), "delivered", 80, 50, 40),
        ("ORD-1004", "C-102", "Dosa Corner", _items(("Masala Dosa", 2, 120)), "delivered", 3 * 24 * 60, 3 * 24 * 60 - 30, 3 * 24 * 60 - 35),
        ("ORD-1005", "C-103", "Punjabi Dhaba", _items(("Dal Makhani", 1, 260), ("Butter Naan", 3, 60)), "delivered", 150, 115, 60),
        ("ORD-1006", "C-103", "Royal Caterers", _items(("Party Pack Veg", 4, 650)), "delivered", 120, 70, 70),
        ("ORD-1007", "C-104", "Wok Express", _items(("Hakka Noodles", 1, 220), ("Manchurian", 1, 210)), "cancelled_by_restaurant", 60, 20, None),
        ("ORD-1008", "C-105", "Cafe Mocha", _items(("Cold Coffee", 1, 190)), "delivered", 70, 40, 38),
        ("ORD-1009", "C-105", "Tandoor Nights", _items(("Paneer Tikka", 1, 340), ("Lachha Paratha", 2, 70)), "delivered", 50, 20, 25),
        ("ORD-1010", "C-104", "Sweet Truths", _items(("Chocolate Cake 1kg", 1, 900), ("Candles", 1, 50)), "delivered", 200, 160, 150),
    ]
    out = []
    for oid, cid, rest, items, status, placed, promised, delivered in rows:
        out.append({"id": oid, "customer_id": cid, "restaurant": rest, "items": items,
                    "value_inr": float(sum(i["qty"] * i["price_inr"] for i in items)), "status": status,
                    "placed_at": t(placed), "promised_at": t(promised), "delivered_at": t(delivered),
                    "payment_method": "UPI" if oid[-1] in "13579" else "card"})
    return out


class OrdersDB:
    def __init__(self, path: str):
        self.path = path
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.reset()

    def reset(self) -> None:
        now = datetime.now(IST)
        with _lock:
            c = self.conn
            for tbl in ("customers", "orders", "refunds", "escalations"):
                c.execute(f"DROP TABLE IF EXISTS {tbl}")
            c.executescript(SCHEMA)
            c.executemany("INSERT INTO customers VALUES (?,?,?,?,?)", CUSTOMERS)
            for o in _orders(now):
                c.execute("INSERT INTO orders VALUES (?,?,?,?,?,?,?,?,?,?)",
                          (o["id"], o["customer_id"], o["restaurant"], json.dumps(o["items"]), o["value_inr"], o["status"],
                           o["placed_at"], o["promised_at"], o["delivered_at"], o["payment_method"]))
            # Vikram (C-105) already received 3 refunds this month -> policy R1 escalates his claims
            for i in range(3):
                c.execute("INSERT INTO refunds VALUES (?,?,?,?,?,?,?)",
                          (f"RF-H{i}", f"ORD-09{i}", 150.0, "historic", "R6", (now - timedelta(days=5 + i)).isoformat(), "history"))
            c.commit()
        self.seeded_at = now.timestamp()

    def query(self, sql: str, args: tuple = ()) -> list[dict[str, Any]]:
        with _lock:
            return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def execute(self, sql: str, args: tuple = ()) -> None:
        with _lock:
            self.conn.execute(sql, args)
            self.conn.commit()

    def order(self, order_id: str) -> dict[str, Any] | None:
        rows = self.query("SELECT * FROM orders WHERE upper(id) = upper(?)", (order_id.strip(),))
        if not rows:
            return None
        o = rows[0]
        o["items"] = json.loads(o["items"])
        return o

    def refunds_last_30d(self, customer_id: str) -> int:
        since = (datetime.now(IST) - timedelta(days=30)).isoformat()
        r = self.query("SELECT count(*) AS n FROM refunds r LEFT JOIN orders o ON o.id = r.order_id "
                       "WHERE (o.customer_id = ? OR (r.source = 'history' AND ? = 'C-105')) AND r.created_at >= ?",
                       (customer_id, customer_id, since))
        return int(r[0]["n"])
