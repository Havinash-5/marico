"""Workbook import and persistent records for the simulator."""
import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile
from zoneinfo import ZoneInfo

from .replenishment import frequency

IST = ZoneInfo("Asia/Kolkata")
CROSS_SELL = {
    "Saffola Gold replenishment": ("P006", "P007"),
    "Parachute 200 ml to 500 ml trade-up": ("P001",),
    "Livon / Set Wet personal care cross-sell": ("P012", "P013", "P014", "P015"),
    "Saffola Oats cross-sell": ("P009", "P010"),
    "No clear opportunity": (),
}
ACTIVITY_TABLES = {
    "callback": "callbacks", "distribution_complaint": "complaints",
    "live_transfer": "escalations", "sales_request": "escalations", "human_escalation": "escalations",
    "restock_followup": "pending_requirements", "competitor_insight": "market_insights",
    "wrong_number": "contact_verification", "preference_update": "preference_updates",
}
NS = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


def read_workbook(path):
    """Read values from the supplied Excel workbook without installing packages."""
    with ZipFile(path) as archive:
        def xml(name):
            return ET.fromstring(archive.read(name))

        def cell_text(el):
            return "".join(node.text or "" for node in el.findall(".//s:t", NS))

        shared = [cell_text(el) for el in xml("xl/sharedStrings.xml")] if (
            "xl/sharedStrings.xml" in archive.namelist()
        ) else []
        relations = {el.get("Id"): el.get("Target") for el in xml("xl/_rels/workbook.xml.rels")}
        tables = {}
        for sheet in xml("xl/workbook.xml").findall("s:sheets/s:sheet", NS):
            relation = sheet.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id")
            target = relations[relation]
            location = target.lstrip("/") if target.startswith("/") else "xl/" + target
            rows = []
            for row in xml(location).findall("s:sheetData/s:row", NS):
                values = {}
                for cell in row:
                    column = re.match(r"[A-Z]+", cell.get("r")).group()
                    value = cell.findtext("s:v", default="", namespaces=NS)
                    if cell.get("t") == "s":
                        value = shared[int(value)]
                    elif cell.get("t") == "inlineStr":
                        value = cell_text(cell)
                    values[column] = value
                rows.append(values)
            headers = rows[0]
            tables[sheet.get("name")] = [
                {name: row.get(column, "") for column, name in headers.items() if name}
                for row in rows[1:]
            ]
        return tables


def rupees(paise):
    whole, fraction = divmod(paise, 100)
    return str(whole) if fraction == 0 else f"{whole}.{fraction:02d}"


class PriceChanged(Exception):
    """The retailer must approve a new summary after a billing-price change."""


class Data:
    def __init__(self, workbook, database):
        self.database = Path(database)
        self.database.parent.mkdir(parents=True, exist_ok=True)
        tables = read_workbook(workbook)
        self.retailers = {r["Retailer_ID"]: r for r in tables["Retailer_Master"]}
        self.preferences = {r["Retailer_ID"]: r for r in tables["Retailer_Preferences"]}
        self.catalog = {}
        for row in tables["Product_Master"]:
            sku = row["SKU_ID"]
            self.catalog[sku] = {
                "sku": sku, "name": row["Product_Name"], "pack": row["Pack_Size"],
                "brand": row["Brand"], "unit": row["Selling_Unit"], "category": row["Category"],
                "mrp_paise": int(Decimal(row["MRP_INR"]) * 100),
                "price_paise": int(Decimal(row["Distributor_Billing_Price_INR"]) * 100),
                "minimum": int(row["MOQ_Units"]),
            }
        self.history = {rid: {} for rid in self.retailers}
        for row in sorted(tables["Purchase_History"], key=lambda r: r["Order_Date"], reverse=True):
            self.history[row["Retailer_ID"]].setdefault(row["SKU_ID"], row)
        with self.connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS inventory (
                    distributor TEXT, sku TEXT, quantity INTEGER CHECK(quantity >= 0),
                    PRIMARY KEY(distributor, sku)
                );
                CREATE TABLE IF NOT EXISTS flags (
                    retailer TEXT PRIMARY KEY, wrong_number INTEGER DEFAULT 0,
                    do_not_call INTEGER DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS records (
                    id INTEGER PRIMARY KEY, kind TEXT, retailer TEXT,
                    created TEXT, details TEXT, status TEXT
                );
                CREATE TABLE IF NOT EXISTS orders (
                    call_id TEXT PRIMARY KEY, retailer TEXT, distributor TEXT,
                    created TEXT, details TEXT
                );
            """)
            db.executescript("""
                CREATE TABLE IF NOT EXISTS call_logs (
                    id TEXT PRIMARY KEY, retailer TEXT NOT NULL, started TEXT NOT NULL,
                    updated TEXT NOT NULL, source TEXT NOT NULL, outcomes TEXT NOT NULL,
                    snapshot TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS call_logs_retailer_date ON call_logs(retailer, started);
                CREATE TABLE IF NOT EXISTS draft_orders (
                    call_id TEXT PRIMARY KEY, retailer TEXT, updated TEXT, status TEXT, items TEXT
                );
                CREATE TABLE IF NOT EXISTS order_items (
                    call_id TEXT, sku TEXT, quantity INTEGER, billing_price_paise INTEGER,
                    PRIMARY KEY(call_id, sku)
                );
            """)
            for table in set(ACTIVITY_TABLES.values()):
                db.execute(f"CREATE TABLE IF NOT EXISTS {table} (record_id INTEGER PRIMARY KEY, payload TEXT NOT NULL)")
            for kind, table in ACTIVITY_TABLES.items():
                db.execute(f"INSERT OR IGNORE INTO {table} SELECT id,details FROM records WHERE kind=?", (kind,))
            orders = db.execute("SELECT call_id,details FROM orders").fetchall()
            for row in orders:
                self._save_order_items(db, row["call_id"], json.loads(row["details"])["items"])
            db.executemany(
                "INSERT OR IGNORE INTO inventory VALUES (?, ?, ?)",
                [(r["Distributor_ID"], r["SKU_ID"], int(r["Available_Stock_Units"]))
                 for r in tables["Distributor_Inventory"]],
            )

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.database, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def label(self, sku):
        product = self.catalog[sku]
        return f'{product["name"]} {product["pack"]}'

    def priced(self, sku):
        return f'{self.label(sku)} (₹{rupees(self.catalog[sku]["price_paise"])} per unit)'

    def distributor(self, retailer):
        return self.retailers[retailer]["Distributor_ID"]

    def stock(self, retailer, sku):
        try:
            with self.connection() as db:
                row = db.execute(
                    "SELECT quantity FROM inventory WHERE distributor=? AND sku=?",
                    (self.distributor(retailer), sku),
                ).fetchone()
        except sqlite3.Error:
            return None
        return row["quantity"] if row else None

    def calling_priority(self, retailer, now):
        cycle = frequency(self.preferences[retailer])
        latest = max((row["Order_Date"] for row in self.history[retailer].values()
                      if row["Order_Date"] <= now.date().isoformat()), default="")
        with self.connection() as db:
            order = db.execute("SELECT MAX(created) FROM orders WHERE retailer=? AND created<=?",
                               (retailer, now.isoformat())).fetchone()[0]
        if order:
            latest = max(latest, order[:10])
        days = (now.date() - date.fromisoformat(latest)).days if latest else None
        return {"days_since_purchase": days, "frequency_days": cycle,
                "score": days / cycle if days is not None else 0}

    def eligibility(self, retailer, now, callback=None):
        with self.connection() as db:
            flags = db.execute("SELECT * FROM flags WHERE retailer=?", (retailer,)).fetchone()
        pref = self.preferences[retailer]
        if pref["Do_Not_Call_Flag"].strip().lower() != "no" or (flags and flags["do_not_call"]):
            return "Do Not Call is enabled."
        if flags and flags["wrong_number"]:
            return "This contact is marked as a wrong number."
        if callback is not None:
            if callback["retailer"] != retailer or callback["status"] != "pending":
                return "This callback is no longer pending for the retailer."
            due = datetime.fromisoformat(callback["details"]["due"])
            if now < due:
                return "The retailer’s requested callback time has not arrived."
            if now < due + timedelta(minutes=1):
                return ""
        start, end = [time.fromisoformat(value) for value in pref["Preferred_Calling_Window"].split("-")]
        clock = now.astimezone(IST).time()
        in_window = start <= clock < end if start < end else clock >= start or clock < end
        return "" if in_window else f'Outside the preferred calling window ({pref["Preferred_Calling_Window"]} IST).'

    def flag(self, retailer, kind, now=None, details=None):
        column = {"wrong_number": "wrong_number", "do_not_call": "do_not_call"}[kind]
        with self.connection() as db:
            db.execute("INSERT OR IGNORE INTO flags(retailer) VALUES (?)", (retailer,))
            db.execute(f"UPDATE flags SET {column}=1 WHERE retailer=?", (retailer,))
            db.execute("UPDATE records SET status='cancelled' WHERE retailer=? AND status IN ('pending','ready') "
                       "AND kind IN ('callback','restock_followup','promotion_opt_in')", (retailer,))

            if now is not None:
                activity = "preference_update" if kind == "do_not_call" else "wrong_number"
                payload = dict(details or {})
                if kind == "do_not_call":
                    payload.update({"field": "Do_Not_Call_Flag", "value": "Yes"})
                self._record(db, activity, retailer, now, payload)

    def _record(self, db, kind, retailer, now, details, status="open"):
        payload = json.dumps(details, ensure_ascii=False)
        table = ACTIVITY_TABLES.get(kind)
        row = db.execute(
            "INSERT INTO records(kind,retailer,created,details,status) VALUES (?,?,?,?,?)",
            (kind, retailer, now.isoformat(), "{}" if table else payload, status),
        )
        if table:
            db.execute(f"INSERT INTO {table} VALUES (?,?)", (row.lastrowid, payload))
        return row.lastrowid

    def record(self, kind, retailer, now, details, status="open"):
        with self.connection() as db:
            return self._record(db, kind, retailer, now, details, status)

    def get_record(self, record_id):
        with self.connection() as db:
            row = db.execute("SELECT * FROM records WHERE id=?", (record_id,)).fetchone()
            return self._read_record(db, row) if row else None

    def _read_record(self, db, row):
        table = ACTIVITY_TABLES.get(row["kind"])
        details = db.execute(f"SELECT payload FROM {table} WHERE record_id=?", (row["id"],)).fetchone() if table else None
        return {**dict(row), "details": json.loads(details["payload"] if details else row["details"])}

    def links(self, now):
        with self.connection() as db:
            rows = db.execute("SELECT * FROM records ORDER BY id DESC").fetchall()
            records = [self._read_record(db, row) for row in rows]
            orders = db.execute("SELECT * FROM orders ORDER BY rowid DESC").fetchall()
            logs = db.execute("SELECT * FROM call_logs "
                              "ORDER BY rowid DESC LIMIT 100").fetchall()
        for record in records:
            kind, status = record["kind"], record["status"]
            if kind == "callback" and status == "pending":
                due = datetime.fromisoformat(record["details"]["due"])
                record["due"] = now >= due
                record["can_start"] = record["due"] and not self.eligibility(
                    record["retailer"], now, record
                )
            if kind == "restock_followup" and status in ("pending", "ready"):
                available = self.stock(record["retailer"], record["details"]["sku"])
                record["available"] = available
                record["can_start"] = (status == "ready" and record["details"].get("contact_permission") is True
                                       and bool(available) and not self.eligibility(record["retailer"], now))
        return {"records": records, "orders": [json.loads(row["details"]) for row in orders],
                "call_logs": [self.log_details(row) for row in logs]}

    def log_details(self, row):
        snapshot = json.loads(row["snapshot"])
        outcomes = json.loads(row["outcomes"])
        result = {key: row[key] for key in ("id", "retailer", "started", "updated", "source")}
        return {**result, "outcomes": outcomes, "duration_seconds": snapshot.get("duration_seconds", 0),
                "retailer_response": next((m["text"] for m in reversed(snapshot["transcript"])
                                           if m["role"] == "retailer"), None),
                "saved_draft": snapshot["cart"] if "disconnected" in outcomes else []}

    def save_call(self, snapshot, now, started, source, outcomes, draft_status):
        with self.connection() as db:
            db.execute(
                "INSERT INTO call_logs VALUES (?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                "updated=excluded.updated,outcomes=excluded.outcomes,snapshot=excluded.snapshot",
                (snapshot["id"], snapshot["retailer"], started.isoformat(), now.isoformat(),
                 source, json.dumps(sorted(outcomes)), json.dumps(snapshot, ensure_ascii=False)),
            )
            if snapshot["cart"] or draft_status in ("cancelled", "confirmed") or db.execute(
                "SELECT 1 FROM draft_orders WHERE call_id=?", (snapshot["id"],)
            ).fetchone():
                db.execute(
                    "INSERT INTO draft_orders VALUES (?,?,?,?,?) ON CONFLICT(call_id) DO UPDATE SET "
                    "updated=excluded.updated,status=excluded.status,items=excluded.items",
                    (snapshot["id"], snapshot["retailer"], now.isoformat(), draft_status,
                     json.dumps({line["sku"]: line["quantity"] for line in snapshot["cart"]})),
                )

    def saved_call(self, call_id):
        with self.connection() as db:
            row = db.execute("SELECT snapshot FROM call_logs WHERE id=?", (call_id,)).fetchone()
            if not row:
                return None
            snapshot = json.loads(row["snapshot"])
            order = db.execute("SELECT details FROM orders WHERE call_id=?", (call_id,)).fetchone()
            snapshot["order"] = json.loads(order["details"]) if order else None
            snapshot["state"] = "ended"
            return snapshot

    def recover_interrupted(self):
        with self.connection() as db:
            for row in db.execute("SELECT * FROM call_logs").fetchall():
                snapshot = json.loads(row["snapshot"])
                if snapshot["state"] == "ended":
                    continue
                order = db.execute("SELECT details FROM orders WHERE call_id=?", (row["id"],)).fetchone()
                snapshot["state"] = "ended"
                outcomes = set(json.loads(row["outcomes"]))
                outcomes.add("order_placed" if order else "disconnected")
                snapshot["outcomes"] = sorted(outcomes)
                db.execute("UPDATE call_logs SET snapshot=?,outcomes=? WHERE id=?",
                           (json.dumps(snapshot), json.dumps(sorted(outcomes)), row["id"]))
                db.execute("UPDATE draft_orders SET status=? WHERE call_id=? AND status='open'",
                           ("confirmed" if order else "interrupted", row["id"]))
            db.execute("UPDATE records SET status='ended' WHERE kind='live_transfer' "
                       "AND status IN ('waiting','connected')")

    def claim_record(self, record_id, status, expected):
        with self.connection() as db:
            return db.execute(
                "UPDATE records SET status=? WHERE id=? AND status=?",
                (status, record_id, expected),
            ).rowcount == 1

    def lines(self, cart):
        return [
            {**self.catalog[sku], "quantity": qty, "total_paise": qty * self.catalog[sku]["price_paise"]}
            for sku, qty in cart.items()
        ]

    def checkout(self, call_id, retailer, cart, now, quoted_prices=None):
        """Commit the confirmed order and stock update together, once per call."""
        distributor = self.distributor(retailer)
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT details FROM orders WHERE call_id=?", (call_id,)).fetchone()
            if existing:
                return json.loads(existing["details"]), {}
            if not cart:
                raise ValueError("An empty order cannot be confirmed.")
            if quoted_prices is not None and quoted_prices != {
                sku: self.catalog[sku]["price_paise"] for sku in cart
            }:
                raise PriceChanged
            insufficient = {}
            for sku, quantity in cart.items():
                if sku not in self.catalog or type(quantity) is not int or quantity < self.catalog[sku]["minimum"]:
                    raise ValueError("Invalid SKU or quantity.")
                if self.catalog[sku]["price_paise"] <= 0:
                    raise ValueError("The distributor billing price cannot be verified.")
                row = db.execute(
                    "SELECT quantity FROM inventory WHERE distributor=? AND sku=?", (distributor, sku),
                ).fetchone()
                available = row["quantity"] if row else None
                if available is None or quantity > available:
                    insufficient[sku] = available
            if insufficient:
                return None, insufficient
            for sku, quantity in cart.items():
                db.execute("UPDATE inventory SET quantity=quantity-? WHERE distributor=? AND sku=?",
                           (quantity, distributor, sku))
            lines = self.lines(cart)
            order = {
                "order_id": f"MAR-{call_id}", "retailer_id": retailer, "distributor_id": distributor,
                "currency": "INR", "status": "confirmed", "confirmed_at": now.isoformat(),
                "items": lines, "total_paise": sum(line["total_paise"] for line in lines),
            }
            db.execute("INSERT INTO orders VALUES (?, ?, ?, ?, ?)",
                       (call_id, retailer, distributor, now.isoformat(), json.dumps(order)))
            self._save_order_items(db, call_id, lines)
            return order, {}

    def _save_order_items(self, db, call_id, lines):
        db.executemany("INSERT OR IGNORE INTO order_items VALUES (?,?,?,?)", [
            (call_id, line["sku"], line["quantity"], line["price_paise"]) for line in lines
        ])

    def purchases(self, retailer, now=None):
        purchases = {sku: dict(row) for sku, row in self.history[retailer].items()}
        with self.connection() as db:
            rows = db.execute("SELECT details FROM orders WHERE retailer=? AND created<=? ORDER BY created",
                              (retailer, now.isoformat() if now else "9999"))
            for row in rows:
                order = json.loads(row["details"])
                for line in order["items"]:
                    purchases[line["sku"]] = {
                        **purchases.get(line["sku"], {}),
                        "Order_Date": order["confirmed_at"][:10],
                        "Last_Order_Quantity_Units": str(line["quantity"]),
                    }
        return purchases

    def previous_order_skus(self, retailer, now=None):
        with self.connection() as db:
            row = db.execute("SELECT details FROM orders WHERE retailer=? AND created<=? ORDER BY created DESC LIMIT 1",
                             (retailer, now.isoformat() if now else "9999")).fetchone()
        if row:
            return {line["sku"] for line in json.loads(row["details"])["items"]}
        history = self.history[retailer]
        latest = max((row["Order_Date"] for row in history.values()), default="")
        return {sku for sku, row in history.items() if row["Order_Date"] == latest}

    def restock(self, distributor, sku, quantity):
        if distributor not in {r["Distributor_ID"] for r in self.retailers.values()} or sku not in self.catalog:
            raise ValueError("Use a known distributor and SKU.")
        if quantity < 0:
            raise ValueError("Inventory cannot be negative.")
        with self.connection() as db:
            db.execute("INSERT INTO inventory VALUES (?, ?, ?) ON CONFLICT(distributor,sku) "
                       "DO UPDATE SET quantity=excluded.quantity", (distributor, sku, quantity))
            for row in db.execute("SELECT * FROM records WHERE kind='restock_followup' AND status IN ('pending','ready')").fetchall():
                details = self._read_record(db, row)["details"]
                if self.distributor(row["retailer"]) == distributor and details["sku"] == sku:
                    db.execute("UPDATE records SET status=? WHERE id=?", ("ready" if quantity else "pending", row["id"]))
