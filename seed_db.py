"""Create and seed data/enterprise_ops.db for the MCP SQL tool.

Run from the project root:  uv run python seed_db.py
Re-running deletes and rebuilds the database, so it is safe to repeat.
"""

import sqlite3
from pathlib import Path

DB_PATH = Path("data") / "enterprise_ops.db"

SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE customers (
    customer_id   INTEGER PRIMARY KEY,
    company_name  TEXT NOT NULL,
    contact_name  TEXT NOT NULL,
    email         TEXT NOT NULL UNIQUE,
    city          TEXT NOT NULL,
    state         TEXT NOT NULL
);

CREATE TABLE products (
    sku         TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    category    TEXT NOT NULL,
    unit_price  REAL NOT NULL CHECK (unit_price >= 0)
);

CREATE TABLE warehouses (
    warehouse_id  INTEGER PRIMARY KEY,
    name          TEXT NOT NULL,
    city          TEXT NOT NULL,
    state         TEXT NOT NULL,
    latitude      REAL NOT NULL,
    longitude     REAL NOT NULL
);

CREATE TABLE inventory (
    warehouse_id  INTEGER NOT NULL REFERENCES warehouses(warehouse_id),
    sku           TEXT    NOT NULL REFERENCES products(sku),
    on_hand       INTEGER NOT NULL CHECK (on_hand >= 0),
    reserved      INTEGER NOT NULL DEFAULT 0 CHECK (reserved >= 0),
    reorder_level INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (warehouse_id, sku)
);

CREATE TABLE orders (
    order_id      INTEGER PRIMARY KEY,
    customer_id   INTEGER NOT NULL REFERENCES customers(customer_id),
    warehouse_id  INTEGER NOT NULL REFERENCES warehouses(warehouse_id),
    status        TEXT NOT NULL
                  CHECK (status IN ('pending','processing','shipped','delivered','cancelled')),
    order_date    TEXT NOT NULL,
    total_amount  REAL NOT NULL CHECK (total_amount >= 0)
);

CREATE TABLE order_items (
    order_id    INTEGER NOT NULL REFERENCES orders(order_id),
    sku         TEXT    NOT NULL REFERENCES products(sku),
    quantity    INTEGER NOT NULL CHECK (quantity > 0),
    unit_price  REAL    NOT NULL CHECK (unit_price >= 0),
    PRIMARY KEY (order_id, sku)
);

CREATE INDEX idx_orders_customer  ON orders(customer_id);
CREATE INDEX idx_orders_warehouse ON orders(warehouse_id);
CREATE INDEX idx_inventory_sku    ON inventory(sku);
"""

CUSTOMERS = [
    (1, "Cascade Build Supply", "Maria Lopez", "maria@cascadebuild.example", "Seattle", "WA"),
    (2, "Rainier Freight Co.", "James Carter", "jcarter@rainierfreight.example", "Tacoma", "WA"),
    (3, "Evergreen Retail Group", "Priya Nair", "priya@evergreenretail.example", "Bellevue", "WA"),
    (4, "Columbia Outfitters", "Tom Nguyen", "tom@columbiaoutfit.example", "Portland", "OR"),
    (5, "Gem State Hardware", "Olivia Brooks", "olivia@gemstatehw.example", "Boise", "ID"),
    (6, "Inland Northwest Logistics", "Daniel Kim", "dkim@inwlogistics.example", "Spokane", "WA"),
    (7, "Puget Sound Marine Supply", "Hannah Schmidt", "hannah@pugetmarine.example", "Everett", "WA"),
    (8, "Willamette Packaging", "Carlos Ortiz", "carlos@willamettepack.example", "Salem", "OR"),
]

PRODUCTS = [
    ("SKU-90210", "Heavy-Duty Pallet Wrap (case of 6)", "Packaging", 89.50),
    ("SKU-10458", "Cordless Impact Driver", "Tools", 129.99),
    ("SKU-20231", "Safety Helmet Class E", "Safety", 24.75),
    ("SKU-30377", "LED Work Light", "Electrical", 54.20),
    ("SKU-40512", "Steel Toe Work Boots", "Safety", 112.00),
    ("SKU-50689", "Hydraulic Hand Pallet Jack", "Equipment", 349.00),
    ("SKU-60744", "Packing Tape (12-pack)", "Packaging", 31.40),
    ("SKU-70815", "Thermal Shipping Labels (4 rolls)", "Packaging", 42.60),
    ("SKU-80926", "2D Barcode Scanner", "Electronics", 198.00),
    ("SKU-91033", "Forklift Battery Charger", "Equipment", 875.00),
]

WAREHOUSES = [
    (1, "Seattle Distribution Center", "Seattle", "WA", 47.6062, -122.3321),
    (2, "Portland Fulfillment Hub", "Portland", "OR", 45.5152, -122.6784),
    (3, "Boise Regional Depot", "Boise", "ID", 43.6150, -116.2023),
    (4, "Spokane Cross-Dock", "Spokane", "WA", 47.6588, -117.4260),
]

# (warehouse_id, sku, on_hand, reserved, reorder_level)
INVENTORY = [
    # Seattle (all products)
    (1, "SKU-90210", 120, 35, 40),
    (1, "SKU-10458", 64, 10, 20),
    (1, "SKU-20231", 300, 45, 100),
    (1, "SKU-30377", 85, 12, 30),
    (1, "SKU-40512", 18, 6, 25),
    (1, "SKU-50689", 14, 2, 5),
    (1, "SKU-60744", 220, 40, 80),
    (1, "SKU-70815", 150, 20, 60),
    (1, "SKU-80926", 27, 4, 10),
    (1, "SKU-91033", 6, 1, 3),
    # Portland
    (2, "SKU-90210", 75, 20, 30),
    (2, "SKU-10458", 40, 8, 15),
    (2, "SKU-20231", 180, 30, 80),
    (2, "SKU-60744", 130, 25, 50),
    (2, "SKU-80926", 12, 3, 8),
    (2, "SKU-91033", 4, 0, 2),
    # Boise
    (3, "SKU-90210", 30, 5, 20),
    (3, "SKU-40512", 55, 10, 20),
    (3, "SKU-50689", 8, 1, 4),
    (3, "SKU-70815", 90, 15, 40),
    # Spokane
    (4, "SKU-90210", 22, 12, 20),
    (4, "SKU-30377", 35, 5, 15),
    (4, "SKU-60744", 70, 10, 30),
    (4, "SKU-80926", 9, 2, 6),
]

# (order_id, customer_id, warehouse_id, status, order_date)
ORDERS = [
    (4488, 2, 1, "delivered", "2026-11-03"),
    (4489, 3, 1, "delivered", "2026-11-05"),
    (4490, 4, 2, "shipped", "2026-11-09"),
    (4491, 5, 3, "shipped", "2026-11-10"),
    (4492, 1, 1, "processing", "2026-11-16"),  # the scenario order
    (4493, 6, 4, "pending", "2026-11-16"),
    (4494, 7, 1, "pending", "2026-11-17"),
    (4495, 8, 2, "processing", "2026-11-17"),
    (4496, 3, 1, "cancelled", "2026-11-12"),
    (4497, 2, 1, "pending", "2026-11-17"),
]

# (order_id, sku, quantity); unit_price is copied from products
ORDER_ITEMS = [
    (4488, "SKU-60744", 30),
    (4488, "SKU-70815", 20),
    (4489, "SKU-20231", 60),
    (4489, "SKU-40512", 12),
    (4490, "SKU-10458", 8),
    (4491, "SKU-50689", 2),
    (4492, "SKU-90210", 40),  # 40 x 89.50 = 3580.00
    (4493, "SKU-30377", 10),
    (4493, "SKU-80926", 3),
    (4494, "SKU-91033", 1),
    (4494, "SKU-50689", 1),
    (4495, "SKU-90210", 25),
    (4496, "SKU-10458", 5),
    (4497, "SKU-60744", 50),
]


def build() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    if DB_PATH.exists():
        DB_PATH.unlink()

    conn = sqlite3.connect(DB_PATH)
    try:
        conn.executescript(SCHEMA)
        conn.execute("PRAGMA foreign_keys = ON")

        conn.executemany("INSERT INTO customers VALUES (?,?,?,?,?,?)", CUSTOMERS)
        conn.executemany("INSERT INTO products VALUES (?,?,?,?)", PRODUCTS)
        conn.executemany("INSERT INTO warehouses VALUES (?,?,?,?,?,?)", WAREHOUSES)
        conn.executemany("INSERT INTO inventory VALUES (?,?,?,?,?)", INVENTORY)

        prices = {sku: price for sku, _, _, price in PRODUCTS}
        totals: dict[int, float] = {}
        for order_id, sku, qty in ORDER_ITEMS:
            totals[order_id] = round(totals.get(order_id, 0.0) + qty * prices[sku], 2)

        for order_id, cust, wh, status, date in ORDERS:
            conn.execute(
                "INSERT INTO orders VALUES (?,?,?,?,?,?)",
                (order_id, cust, wh, status, date, totals[order_id]),
            )
        for order_id, sku, qty in ORDER_ITEMS:
            conn.execute(
                "INSERT INTO order_items VALUES (?,?,?,?)",
                (order_id, sku, qty, prices[sku]),
            )

        conn.commit()
    finally:
        conn.close()


if __name__ == "__main__":
    build()
    print(f"Created {DB_PATH}")
