"""Local SQLite persistence and POS business logic for Kassorama POS."""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


def round_chf_05(value: float) -> float:
    """Swiss 5-Rappen rounding (nearest 0.05 CHF)."""
    return round(round(float(value) * 20.0) / 20.0, 2)


def now_iso() -> str:
    return datetime.now().astimezone().isoformat()


def format_display_timestamp(iso_str: Optional[str]) -> str:
    if not iso_str:
        return datetime.now().strftime("%d.%m.%Y %H:%M")
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone()
        return dt.strftime("%d.%m.%Y %H:%M")
    except ValueError:
        return iso_str


def parse_sort_key(iso_str: Optional[str]) -> float:
    if not iso_str:
        return 0.0
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            return dt.timestamp()
        return dt.timestamp()
    except ValueError:
        return 0.0


def extract_day_key(iso_str: Optional[str]) -> str:
    if not iso_str:
        return datetime.now().strftime("%Y-%m-%d")
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone()
        return dt.strftime("%Y-%m-%d")
    except ValueError:
        return iso_str[:10]


def format_day_label(day_key: str) -> str:
    try:
        dt = datetime.strptime(day_key, "%Y-%m-%d")
        return dt.strftime("%d.%m.%Y")
    except ValueError:
        return day_key


def format_time_label(iso_str: Optional[str]) -> str:
    if not iso_str:
        return ""
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone()
        return dt.strftime("%H:%M")
    except ValueError:
        return ""


class PosDatabase:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA foreign_keys=ON;")
        self._init_schema()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT
                );

                CREATE TABLE IF NOT EXISTS cash_registers (
                    id INTEGER PRIMARY KEY,
                    name TEXT NOT NULL,
                    status TEXT,
                    amount REAL NOT NULL DEFAULT 0.0,
                    stock_location_id INTEGER,
                    precreated_tabs TEXT DEFAULT '',
                    terminal_ip TEXT DEFAULT '',
                    terminal_port INTEGER DEFAULT 4100,
                    printer_ip TEXT DEFAULT '',
                    printer_port INTEGER DEFAULT 8081,
                    is_primary INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS sections (
                    id INTEGER PRIMARY KEY,
                    cash_register_id INTEGER NOT NULL,
                    name TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS article_sections (
                    section_id INTEGER NOT NULL,
                    article_id INTEGER NOT NULL,
                    sort_order INTEGER,
                    PRIMARY KEY (section_id, article_id)
                );

                CREATE TABLE IF NOT EXISTS article_categories (
                    id INTEGER PRIMARY KEY,
                    name TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS articles (
                    id INTEGER PRIMARY KEY,
                    name TEXT NOT NULL,
                    sku TEXT DEFAULT '',
                    barcode TEXT DEFAULT '',
                    price REAL NOT NULL DEFAULT 0.0,
                    price_type TEXT NOT NULL DEFAULT 'fixed',
                    status TEXT DEFAULT 'active',
                    is_voucher INTEGER NOT NULL DEFAULT 0,
                    article_category_id INTEGER,
                    booking_account TEXT DEFAULT '',
                    tax_rate REAL NOT NULL DEFAULT 0.0,
                    picture TEXT DEFAULT '',
                    image_path TEXT,
                    image_checksum TEXT,
                    local_image_path TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_articles_barcode ON articles(barcode);
                CREATE INDEX IF NOT EXISTS idx_articles_sku ON articles(sku);
                CREATE INDEX IF NOT EXISTS idx_articles_status ON articles(status);

                CREATE TABLE IF NOT EXISTS variants (
                    id INTEGER PRIMARY KEY,
                    article_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    sku TEXT DEFAULT '',
                    barcode TEXT DEFAULT '',
                    price REAL NOT NULL DEFAULT 0.0,
                    picture TEXT DEFAULT '',
                    image_path TEXT,
                    image_checksum TEXT,
                    local_image_path TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_variants_article ON variants(article_id);
                CREATE INDEX IF NOT EXISTS idx_variants_barcode ON variants(barcode);

                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY,
                    name TEXT NOT NULL,
                    pin TEXT NOT NULL,
                    role TEXT DEFAULT '',
                    image_path TEXT,
                    image_checksum TEXT,
                    local_image_path TEXT
                );

                CREATE TABLE IF NOT EXISTS orders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    server_id INTEGER UNIQUE,
                    client_uuid TEXT UNIQUE,
                    cash_register_id INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    name TEXT,
                    total_amount REAL NOT NULL DEFAULT 0.0,
                    discount REAL NOT NULL DEFAULT 0.0,
                    voucher TEXT DEFAULT '',
                    voucher_code TEXT DEFAULT '',
                    voucher_amount REAL NOT NULL DEFAULT 0.0,
                    payment_method TEXT DEFAULT '',
                    amount_tendered REAL NOT NULL DEFAULT 0.0,
                    change_amount REAL NOT NULL DEFAULT 0.0,
                    user_name TEXT DEFAULT '',
                    exported_to_bexio INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    synced_at TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_orders_reg_status ON orders(cash_register_id, status);

                CREATE TABLE IF NOT EXISTS order_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
                    article_id INTEGER NOT NULL,
                    variant_id INTEGER,
                    article_name TEXT NOT NULL,
                    variant_name TEXT,
                    quantity INTEGER NOT NULL DEFAULT 1,
                    unit_price REAL NOT NULL DEFAULT 0.0,
                    gross_price REAL NOT NULL DEFAULT 0.0,
                    discount REAL NOT NULL DEFAULT 0.0,
                    net_price REAL NOT NULL DEFAULT 0.0,
                    tax_rate REAL NOT NULL DEFAULT 0.0,
                    price_type TEXT NOT NULL DEFAULT 'fixed',
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_order_items_order ON order_items(order_id);

                CREATE TABLE IF NOT EXISTS transactions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    server_id INTEGER UNIQUE,
                    client_uuid TEXT UNIQUE,
                    cash_register_id INTEGER NOT NULL,
                    transaction_type TEXT NOT NULL,
                    amount REAL NOT NULL DEFAULT 0.0,
                    description TEXT DEFAULT '',
                    user_name TEXT DEFAULT '',
                    exported_to_bexio INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    synced_at TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_transactions_reg ON transactions(cash_register_id);

                CREATE TABLE IF NOT EXISTS sync_queue (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    client_uuid TEXT NOT NULL UNIQUE,
                    cash_register_id INTEGER NOT NULL,
                    event_type TEXT NOT NULL,
                    occurred_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    synced_at TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_sync_queue_status ON sync_queue(status, id);
                """
            )
            # Migrate existing databases that predate user avatar columns
            existing_user_cols = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(users)").fetchall()
            }
            for col_name, col_def in (
                ("image_path", "TEXT"),
                ("image_checksum", "TEXT"),
                ("local_image_path", "TEXT"),
            ):
                if col_name not in existing_user_cols:
                    self._conn.execute(f"ALTER TABLE users ADD COLUMN {col_name} {col_def}")

            # Migrate existing databases that predate exported_to_bexio columns
            for table_name in ("orders", "transactions"):
                cols = {
                    row["name"]
                    for row in self._conn.execute(f"PRAGMA table_info({table_name})").fetchall()
                }
                if "exported_to_bexio" not in cols:
                    self._conn.execute(
                        f"ALTER TABLE {table_name} ADD COLUMN exported_to_bexio INTEGER NOT NULL DEFAULT 0"
                    )
            self._conn.commit()

    # ------------------------------------------------------------------
    # Meta & Bootstrap
    # ------------------------------------------------------------------
    def set_meta(self, key: str, value: Optional[str]) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )
            self._conn.commit()

    def get_meta(self, key: str, default: Optional[str] = None) -> Optional[str]:
        with self._lock:
            row = self._conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
            return row["value"] if row else default

    def has_cached_bootstrap(self, cash_register_id: Optional[int] = None) -> bool:
        with self._lock:
            if cash_register_id is not None:
                reg = self._conn.execute(
                    "SELECT id FROM cash_registers WHERE id = ? AND is_primary = 1",
                    (cash_register_id,),
                ).fetchone()
            else:
                reg = self._conn.execute(
                    "SELECT id FROM cash_registers WHERE is_primary = 1 LIMIT 1"
                ).fetchone()
            user_cnt = self._conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
            return reg is not None and user_cnt > 0

    def get_primary_register(self) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM cash_registers WHERE is_primary = 1 LIMIT 1"
            ).fetchone()
            return dict(row) if row else None

    def get_other_registers(self, cash_register_id: int) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, name, status FROM cash_registers WHERE id != ? AND status = 'active' ORDER BY name ASC",
                (cash_register_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def apply_bootstrap(self, data: Dict[str, Any]) -> None:
        """Atomically persist server bootstrap snapshot while preserving local state and image cache paths."""
        with self._lock:
            reg = data["cash_register"]
            reg_id = int(reg["id"])
            pending_sync_count = self._conn.execute(
                "SELECT COUNT(*) AS c FROM sync_queue WHERE status != 'synced'"
            ).fetchone()["c"]

            # Keep local cash balance if we still have unsynced local events
            existing_reg = self._conn.execute(
                "SELECT id, amount FROM cash_registers WHERE id = ?", (reg_id,)
            ).fetchone()
            effective_amount = (
                float(existing_reg["amount"])
                if (existing_reg is not None and pending_sync_count > 0)
                else float(reg.get("amount") or 0.0)
            )

            # Preserve existing cached local image paths if checksum matches
            existing_article_images = {
                r["id"]: (r["image_checksum"], r["local_image_path"])
                for r in self._conn.execute(
                    "SELECT id, image_checksum, local_image_path FROM articles WHERE local_image_path IS NOT NULL"
                ).fetchall()
            }
            existing_variant_images = {
                r["id"]: (r["image_checksum"], r["local_image_path"])
                for r in self._conn.execute(
                    "SELECT id, image_checksum, local_image_path FROM variants WHERE local_image_path IS NOT NULL"
                ).fetchall()
            }
            existing_user_images = {
                r["id"]: (r["image_checksum"], r["local_image_path"])
                for r in self._conn.execute(
                    "SELECT id, image_checksum, local_image_path FROM users WHERE local_image_path IS NOT NULL"
                ).fetchall()
            }

            cur = self._conn.cursor()
            cur.execute("BEGIN")
            try:
                cur.execute("DELETE FROM cash_registers")
                cur.execute(
                    """
                    INSERT INTO cash_registers
                    (id, name, status, amount, stock_location_id, precreated_tabs,
                     terminal_ip, terminal_port, printer_ip, printer_port, is_primary)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                    """,
                    (
                        reg_id,
                        reg.get("name") or "",
                        reg.get("status") or "active",
                        round(effective_amount, 2),
                        reg.get("stock_location_id"),
                        reg.get("precreated_tabs") or "",
                        reg.get("terminal_ip") or "",
                        int(reg.get("terminal_port") or 4100),
                        reg.get("printer_ip") or "",
                        int(reg.get("printer_port") or 8081),
                    ),
                )
                for other in data.get("other_registers") or []:
                    if int(other["id"]) == reg_id:
                        continue
                    cur.execute(
                        """
                        INSERT INTO cash_registers (id, name, status, is_primary)
                        VALUES (?, ?, ?, 0)
                        """,
                        (int(other["id"]), other.get("name") or "", other.get("status") or "active"),
                    )

                # Sections & article_sections
                cur.execute("DELETE FROM article_sections")
                cur.execute("DELETE FROM sections")
                for sec in data.get("sections") or []:
                    sec_id = int(sec["id"])
                    cur.execute(
                        "INSERT INTO sections (id, cash_register_id, name) VALUES (?, ?, ?)",
                        (sec_id, reg_id, sec.get("name") or ""),
                    )
                    for asec in sec.get("article_sections") or []:
                        cur.execute(
                            """
                            INSERT OR REPLACE INTO article_sections (section_id, article_id, sort_order)
                            VALUES (?, ?, ?)
                            """,
                            (sec_id, int(asec["article_id"]), asec.get("sort_order")),
                        )

                # Categories
                cur.execute("DELETE FROM article_categories")
                for cat in data.get("article_categories") or []:
                    cur.execute(
                        "INSERT INTO article_categories (id, name) VALUES (?, ?)",
                        (int(cat["id"]), cat.get("name") or ""),
                    )

                # Articles
                cur.execute("DELETE FROM articles")
                for art in data.get("articles") or []:
                    aid = int(art["id"])
                    checksum = art.get("image_checksum")
                    prev = existing_article_images.get(aid)
                    local_img = prev[1] if (prev and checksum and prev[0] == checksum) else None
                    cur.execute(
                        """
                        INSERT INTO articles
                        (id, name, sku, barcode, price, price_type, status, is_voucher,
                         article_category_id, booking_account, tax_rate, picture,
                         image_path, image_checksum, local_image_path)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            aid,
                            art.get("name") or "",
                            art.get("sku") or "",
                            art.get("barcode") or "",
                            round(float(art.get("price") or 0.0), 2),
                            art.get("price_type") or "fixed",
                            art.get("status") or "active",
                            1 if art.get("is_voucher") else 0,
                            art.get("article_category_id"),
                            art.get("booking_account") or "",
                            float(art.get("tax_rate") or 0.0),
                            art.get("picture") or "",
                            art.get("image_path"),
                            checksum,
                            local_img,
                        ),
                    )

                # Variants
                cur.execute("DELETE FROM variants")
                for var in data.get("variants") or []:
                    vid = int(var["id"])
                    checksum = var.get("image_checksum")
                    prev = existing_variant_images.get(vid)
                    local_img = prev[1] if (prev and checksum and prev[0] == checksum) else None
                    cur.execute(
                        """
                        INSERT INTO variants
                        (id, article_id, name, sku, barcode, price, picture,
                         image_path, image_checksum, local_image_path)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            vid,
                            int(var["article_id"]),
                            var.get("name") or "",
                            var.get("sku") or "",
                            var.get("barcode") or "",
                            round(float(var.get("price") or 0.0), 2),
                            var.get("picture") or "",
                            var.get("image_path"),
                            checksum,
                            local_img,
                        ),
                    )

                # Users
                cur.execute("DELETE FROM users")
                for usr in data.get("users") or []:
                    uid = int(usr["id"])
                    checksum = usr.get("image_checksum")
                    prev = existing_user_images.get(uid)
                    local_img = prev[1] if (prev and checksum and prev[0] == checksum) else None
                    cur.execute(
                        """
                        INSERT INTO users (id, name, pin, role, image_path, image_checksum, local_image_path)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            uid,
                            usr.get("name") or "",
                            str(usr.get("pin") or ""),
                            usr.get("role") or "",
                            usr.get("image_path"),
                            checksum,
                            local_img,
                        ),
                    )

                # Merge recent completed orders from server (skip if already stored by server_id or client_uuid)
                synced_now = now_iso()
                recent_orders = data.get("recent_orders") or []
                srv_order_ids: List[int] = []
                for ord_data in recent_orders:
                    srv_id = int(ord_data["id"])
                    srv_order_ids.append(srv_id)
                    c_uuid = ord_data.get("client_uuid")
                    exported_flag = 1 if ord_data.get("exported_to_bexio") else 0
                    existing = cur.execute(
                        "SELECT id FROM orders WHERE server_id = ? OR (client_uuid IS NOT NULL AND client_uuid = ?)",
                        (srv_id, c_uuid),
                    ).fetchone()
                    if existing:
                        cur.execute(
                            "UPDATE orders SET server_id = ?, exported_to_bexio = ?, synced_at = COALESCE(synced_at, ?) WHERE id = ?",
                            (srv_id, exported_flag, synced_now, existing["id"]),
                        )
                        continue

                    cur.execute(
                        """
                        INSERT INTO orders
                        (server_id, client_uuid, cash_register_id, status, name, total_amount, discount,
                         voucher, voucher_code, voucher_amount, payment_method, amount_tendered,
                         change_amount, user_name, exported_to_bexio, created_at, updated_at, synced_at)
                        VALUES (?, ?, ?, 'completed', ?, ?, ?, ?, ?, ?, ?, ?, 0.0, ?, ?, ?, ?, ?)
                        """,
                        (
                            srv_id,
                            c_uuid,
                            reg_id,
                            ord_data.get("name"),
                            round(float(ord_data.get("total_amount") or 0.0), 2),
                            round(float(ord_data.get("discount") or 0.0), 2),
                            ord_data.get("voucher") or "",
                            ord_data.get("voucher_code") or "",
                            round(float(ord_data.get("voucher_amount") or 0.0), 2),
                            ord_data.get("payment_method") or "cash",
                            max(
                                0.0,
                                round(
                                    float(ord_data.get("total_amount") or 0.0)
                                    - float(ord_data.get("voucher_amount") or 0.0),
                                    2,
                                ),
                            ),
                            ord_data.get("user_name") or "",
                            exported_flag,
                            ord_data.get("created_at") or synced_now,
                            ord_data.get("updated_at") or ord_data.get("created_at") or synced_now,
                            synced_now,
                        ),
                    )
                    local_order_id = cur.lastrowid
                    for item in ord_data.get("items") or []:
                        cur.execute(
                            """
                            INSERT INTO order_items
                            (order_id, article_id, variant_id, article_name, variant_name,
                             quantity, unit_price, gross_price, discount, net_price, tax_rate, price_type, created_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                local_order_id,
                                int(item["article_id"]),
                                item.get("variant_id"),
                                item.get("article_name") or "",
                                item.get("variant_name"),
                                int(item.get("quantity") or 1),
                                round(float(item.get("unit_price") or 0.0), 2),
                                round(float(item.get("gross_price") or 0.0), 2),
                                round(float(item.get("discount") or 0.0), 2),
                                round(float(item.get("net_price") or 0.0), 2),
                                float(item.get("tax_rate") or 0.0),
                                item.get("price_type") or "fixed",
                                ord_data.get("created_at") or synced_now,
                            ),
                        )

                if pending_sync_count == 0 and "recent_orders" in data:
                    if not srv_order_ids:
                        cur.execute(
                            "DELETE FROM orders WHERE cash_register_id = ? AND status = 'completed' AND server_id IS NOT NULL",
                            (reg_id,),
                        )
                    else:
                        placeholders = ",".join("?" for _ in srv_order_ids)
                        if len(srv_order_ids) < 100:
                            cur.execute(
                                f"DELETE FROM orders WHERE cash_register_id = ? AND status = 'completed' AND server_id IS NOT NULL AND server_id NOT IN ({placeholders})",
                                [reg_id, *srv_order_ids],
                            )
                        else:
                            cur.execute(
                                f"DELETE FROM orders WHERE cash_register_id = ? AND status = 'completed' AND server_id IS NOT NULL AND server_id >= ? AND server_id NOT IN ({placeholders})",
                                [reg_id, min(srv_order_ids), *srv_order_ids],
                            )

                # Merge recent transactions from server
                recent_txs = data.get("recent_transactions") or []
                srv_tx_ids: List[int] = []
                for tx_data in recent_txs:
                    srv_id = int(tx_data["id"])
                    srv_tx_ids.append(srv_id)
                    c_uuid = tx_data.get("client_uuid")
                    exported_flag = 1 if tx_data.get("exported_to_bexio") else 0
                    existing = cur.execute(
                        "SELECT id FROM transactions WHERE server_id = ? OR (client_uuid IS NOT NULL AND client_uuid = ?)",
                        (srv_id, c_uuid),
                    ).fetchone()
                    if existing:
                        cur.execute(
                            "UPDATE transactions SET server_id = ?, exported_to_bexio = ?, synced_at = COALESCE(synced_at, ?) WHERE id = ?",
                            (srv_id, exported_flag, synced_now, existing["id"]),
                        )
                        continue

                    cur.execute(
                        """
                        INSERT INTO transactions
                        (server_id, client_uuid, cash_register_id, transaction_type, amount,
                         description, user_name, exported_to_bexio, created_at, synced_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            srv_id,
                            c_uuid,
                            reg_id,
                            tx_data.get("transaction_type") or "",
                            round(float(tx_data.get("amount") or 0.0), 2),
                            tx_data.get("description") or "",
                            tx_data.get("user_name") or "",
                            exported_flag,
                            tx_data.get("created_at") or synced_now,
                            synced_now,
                        ),
                    )

                if pending_sync_count == 0 and "recent_transactions" in data:
                    if not srv_tx_ids:
                        cur.execute(
                            "DELETE FROM transactions WHERE cash_register_id = ? AND server_id IS NOT NULL",
                            (reg_id,),
                        )
                    else:
                        placeholders = ",".join("?" for _ in srv_tx_ids)
                        if len(srv_tx_ids) < 200:
                            cur.execute(
                                f"DELETE FROM transactions WHERE cash_register_id = ? AND server_id IS NOT NULL AND server_id NOT IN ({placeholders})",
                                [reg_id, *srv_tx_ids],
                            )
                        else:
                            cur.execute(
                                f"DELETE FROM transactions WHERE cash_register_id = ? AND server_id IS NOT NULL AND server_id >= ? AND server_id NOT IN ({placeholders})",
                                [reg_id, min(srv_tx_ids), *srv_tx_ids],
                            )

                cur.execute(
                    "INSERT INTO meta(key, value) VALUES ('last_synced_at', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (synced_now,),
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def update_local_image(self, kind: str, record_id: int, local_filename: str) -> None:
        table_map = {
            "article": "articles",
            "variant": "variants",
            "user": "users",
        }
        table = table_map.get(kind)
        if not table:
            raise ValueError(f"Unknown image kind: {kind}")
        with self._lock:
            self._conn.execute(
                f"UPDATE {table} SET local_image_path = ? WHERE id = ?",
                (local_filename, record_id),
            )
            self._conn.commit()

    def list_user_images_to_cache(self) -> List[Dict[str, Any]]:
        with self._lock:
            items: List[Dict[str, Any]] = []
            for r in self._conn.execute(
                "SELECT id, image_path, image_checksum, local_image_path FROM users"
            ).fetchall():
                if r["image_path"]:
                    items.append({"kind": "user", **dict(r)})
            return items

    def list_images_to_cache(self, include_users: bool = True) -> List[Dict[str, Any]]:
        with self._lock:
            items: List[Dict[str, Any]] = []
            if include_users:
                for r in self._conn.execute(
                    "SELECT id, image_path, image_checksum, local_image_path FROM users"
                ).fetchall():
                    if r["image_path"]:
                        items.append({"kind": "user", **dict(r)})
            for r in self._conn.execute(
                "SELECT id, image_path, image_checksum, local_image_path, picture FROM articles"
            ).fetchall():
                if r["image_path"] or (r["picture"] and r["picture"].startswith(("http://", "https://", "/"))):
                    items.append({"kind": "article", **dict(r)})
            for r in self._conn.execute(
                "SELECT id, image_path, image_checksum, local_image_path, picture FROM variants"
            ).fetchall():
                if r["image_path"] or (r["picture"] and r["picture"].startswith(("http://", "https://", "/"))):
                    items.append({"kind": "variant", **dict(r)})
            return items

    # ------------------------------------------------------------------
    # Users & Auth
    # ------------------------------------------------------------------
    def _enrich_user_row(self, row: sqlite3.Row) -> Dict[str, Any]:
        d = {
            "id": row["id"],
            "name": row["name"],
            "role": row["role"],
            "local_image_path": row["local_image_path"],
            "display_image_url": f"/images/{row['local_image_path']}" if row["local_image_path"] else None,
        }
        return d

    def list_users(self) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, name, role, local_image_path FROM users ORDER BY name ASC"
            ).fetchall()
            return [self._enrich_user_row(r) for r in rows]

    def verify_pin(self, user_id: int, pin: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT id, name, pin, role, local_image_path FROM users WHERE id = ?", (user_id,)
            ).fetchone()
            if row and str(row["pin"]) == str(pin):
                return self._enrich_user_row(row)
            return None

    # ------------------------------------------------------------------
    # Catalog, Sections & Search
    # ------------------------------------------------------------------
    def list_sections(self, cash_register_id: int) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, name, cash_register_id FROM sections WHERE cash_register_id = ? ORDER BY id ASC",
                (cash_register_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def _enrich_article_row(self, row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        d["is_voucher"] = bool(d["is_voucher"])
        if d.get("local_image_path"):
            d["display_image_url"] = f"/images/{d['local_image_path']}"
        elif d.get("picture"):
            d["display_image_url"] = d["picture"]
        else:
            d["display_image_url"] = None
        return d

    def get_article_variants(self, article_id: int) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM variants WHERE article_id = ? ORDER BY id ASC",
                (article_id,),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                if d.get("local_image_path"):
                    d["display_image_url"] = f"/images/{d['local_image_path']}"
                elif d.get("picture"):
                    d["display_image_url"] = d["picture"]
                else:
                    d["display_image_url"] = None
                out.append(d)
            return out

    def get_section_articles(self, cash_register_id: int, section_id: Optional[int] = None) -> List[Dict[str, Any]]:
        with self._lock:
            if section_id is None:
                rows = self._conn.execute(
                    "SELECT * FROM articles WHERE status = 'active' ORDER BY name ASC"
                ).fetchall()
                return [self._enrich_article_row(r) for r in rows]

            sec = self._conn.execute(
                "SELECT id, name FROM sections WHERE id = ? AND cash_register_id = ?",
                (section_id, cash_register_id),
            ).fetchone()
            if not sec:
                rows = self._conn.execute(
                    "SELECT * FROM articles WHERE status = 'active' ORDER BY name ASC"
                ).fetchall()
                return [self._enrich_article_row(r) for r in rows]

            cat_rows = self._conn.execute(
                "SELECT id FROM article_categories WHERE LOWER(TRIM(name)) = LOWER(TRIM(?))",
                (sec["name"],),
            ).fetchall()
            cat_ids = [r["id"] for r in cat_rows]

            if cat_ids:
                placeholders = ",".join("?" for _ in cat_ids)
                sql = f"""
                    SELECT DISTINCT a.*,
                           COALESCE(asec.sort_order, 999999) AS effective_sort,
                           CASE WHEN asec.sort_order IS NULL THEN 1 ELSE 0 END AS sort_is_null
                    FROM articles a
                    LEFT JOIN article_sections asec
                           ON asec.article_id = a.id AND asec.section_id = ?
                    WHERE a.status = 'active'
                      AND (asec.section_id = ? OR a.article_category_id IN ({placeholders}))
                    ORDER BY sort_is_null ASC, effective_sort ASC, a.name ASC
                """
                params = [section_id, section_id, *cat_ids]
            else:
                sql = """
                    SELECT DISTINCT a.*,
                           COALESCE(asec.sort_order, 999999) AS effective_sort,
                           CASE WHEN asec.sort_order IS NULL THEN 1 ELSE 0 END AS sort_is_null
                    FROM articles a
                    JOIN article_sections asec
                      ON asec.article_id = a.id AND asec.section_id = ?
                    WHERE a.status = 'active'
                    ORDER BY sort_is_null ASC, effective_sort ASC, a.name ASC
                """
                params = [section_id]

            rows = self._conn.execute(sql, params).fetchall()
            return [self._enrich_article_row(r) for r in rows]

    def search_articles(self, query: str) -> Dict[str, Any]:
        """Exact prioritized search matching PosController#add_item and #show."""
        q = (query or "").strip()
        if not q:
            return {"match_type": "none", "articles": []}

        with self._lock:
            # 1. Exact Variant barcode match
            var_row = self._conn.execute(
                """
                SELECT v.* FROM variants v
                JOIN articles a ON a.id = v.article_id
                WHERE v.barcode = ? AND a.status = 'active'
                LIMIT 1
                """,
                (q,),
            ).fetchone()
            if var_row:
                return {"match_type": "variant", "variant": dict(var_row)}

            # 2. Exact Article barcode
            rows = self._conn.execute(
                "SELECT * FROM articles WHERE status = 'active' AND barcode = ? ORDER BY name ASC",
                (q,),
            ).fetchall()

            # 3. Exact Article SKU
            if not rows:
                rows = self._conn.execute(
                    "SELECT * FROM articles WHERE status = 'active' AND sku = ? ORDER BY name ASC",
                    (q,),
                ).fetchall()

            # 4. Partial Article name OR Variant name (case-insensitive)
            if not rows:
                like_q = f"%{q}%"
                rows = self._conn.execute(
                    """
                    SELECT DISTINCT a.*
                    FROM articles a
                    LEFT JOIN variants v ON v.article_id = a.id
                    WHERE a.status = 'active'
                      AND (LOWER(a.name) LIKE LOWER(?) OR LOWER(COALESCE(v.name, '')) LIKE LOWER(?))
                    ORDER BY a.name ASC
                    """,
                    (like_q, like_q),
                ).fetchall()

            articles = [self._enrich_article_row(r) for r in rows]
            if not articles:
                return {"match_type": "none", "articles": []}
            if len(articles) == 1:
                art = articles[0]
                variants = self.get_article_variants(art["id"])
                if variants:
                    return {"match_type": "choose_variant", "article": art, "variants": variants}
                if art["price_type"] == "free":
                    return {"match_type": "free_price", "article": art}
                return {"match_type": "single_article", "article": art}
            return {"match_type": "multiple", "articles": articles}

    def get_article(self, article_id: int) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM articles WHERE id = ?", (article_id,)).fetchone()
            return self._enrich_article_row(row) if row else None

    def get_tip_article(self) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM articles WHERE barcode = 'tip' LIMIT 1").fetchone()
            return self._enrich_article_row(row) if row else None

    # ------------------------------------------------------------------
    # Cart & Parked Orders
    # ------------------------------------------------------------------
    def _get_or_create_pending_order_unlocked(self, cash_register_id: int) -> Dict[str, Any]:
        row = self._conn.execute(
            "SELECT * FROM orders WHERE cash_register_id = ? AND status = 'pending' ORDER BY id ASC LIMIT 1",
            (cash_register_id,),
        ).fetchone()
        if row:
            return dict(row)
        ts = now_iso()
        cur = self._conn.execute(
            """
            INSERT INTO orders (cash_register_id, status, created_at, updated_at)
            VALUES (?, 'pending', ?, ?)
            """,
            (cash_register_id, ts, ts),
        )
        self._conn.commit()
        row = self._conn.execute("SELECT * FROM orders WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)

    def _serialize_order_with_items_unlocked(self, order_row: Dict[str, Any]) -> Dict[str, Any]:
        items = [
            dict(r)
            for r in self._conn.execute(
                "SELECT * FROM order_items WHERE order_id = ? ORDER BY id ASC",
                (order_row["id"],),
            ).fetchall()
        ]
        total = round(
            sum(
                float(i["net_price"]) if i["net_price"] is not None else float(i["quantity"]) * float(i["unit_price"])
                for i in items
            ),
            2,
        )
        has_item_discounts = any(float(i["discount"] or 0.0) > 0 for i in items)
        total_qty = sum(int(i["quantity"]) for i in items)
        return {
            **order_row,
            "items": items,
            "total": total,
            "total_quantity": total_qty,
            "has_item_discounts": has_item_discounts,
            "updated_at_display": format_display_timestamp(order_row.get("updated_at")),
        }

    def get_current_order(self, cash_register_id: int) -> Dict[str, Any]:
        with self._lock:
            order = self._get_or_create_pending_order_unlocked(cash_register_id)
            return self._serialize_order_with_items_unlocked(order)

    def list_parked_orders(self, cash_register_id: int) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM orders WHERE cash_register_id = ? AND status = 'parked' ORDER BY updated_at DESC, id DESC",
                (cash_register_id,),
            ).fetchall()
            return [self._serialize_order_with_items_unlocked(dict(r)) for r in rows]

    def add_article_item(self, cash_register_id: int, article_id: int) -> Tuple[Dict[str, Any], str]:
        with self._lock:
            art = self._conn.execute("SELECT * FROM articles WHERE id = ?", (article_id,)).fetchone()
            if not art:
                raise ValueError("Artikel nicht gefunden")

            order = self._get_or_create_pending_order_unlocked(cash_register_id)
            existing = self._conn.execute(
                "SELECT * FROM order_items WHERE order_id = ? AND article_id = ? AND variant_id IS NULL LIMIT 1",
                (order["id"], article_id),
            ).fetchone()

            unit_price = round(float(art["price"] or 0.0), 2)
            ts = now_iso()
            if existing:
                new_qty = int(existing["quantity"]) + 1
                gross = round(new_qty * unit_price, 2)
                self._conn.execute(
                    """
                    UPDATE order_items
                    SET quantity = ?, unit_price = ?, gross_price = ?, discount = 0.0, net_price = ?
                    WHERE id = ?
                    """,
                    (new_qty, unit_price, gross, gross, existing["id"]),
                )
            else:
                self._conn.execute(
                    """
                    INSERT INTO order_items
                    (order_id, article_id, variant_id, article_name, variant_name,
                     quantity, unit_price, gross_price, discount, net_price, tax_rate, price_type, created_at)
                    VALUES (?, ?, NULL, ?, NULL, 1, ?, ?, 0.0, ?, ?, ?, ?)
                    """,
                    (
                        order["id"],
                        article_id,
                        art["name"],
                        unit_price,
                        unit_price,
                        unit_price,
                        float(art["tax_rate"] or 0.0),
                        art["price_type"] or "fixed",
                        ts,
                    ),
                )
            self._conn.execute("UPDATE orders SET updated_at = ? WHERE id = ?", (ts, order["id"]))
            self._conn.commit()
            return self.get_current_order(cash_register_id), f"{art['name']} hinzugefügt"

    def add_variant_item(self, cash_register_id: int, variant_id: int) -> Tuple[Dict[str, Any], str]:
        with self._lock:
            var = self._conn.execute("SELECT * FROM variants WHERE id = ?", (variant_id,)).fetchone()
            if not var:
                raise ValueError("Variante nicht gefunden")
            art = self._conn.execute("SELECT * FROM articles WHERE id = ?", (var["article_id"],)).fetchone()
            if not art:
                raise ValueError("Artikel zur Variante nicht gefunden")

            order = self._get_or_create_pending_order_unlocked(cash_register_id)
            existing = self._conn.execute(
                "SELECT * FROM order_items WHERE order_id = ? AND article_id = ? AND variant_id = ? LIMIT 1",
                (order["id"], art["id"], var["id"]),
            ).fetchone()

            unit_price = round(float(var["price"] or 0.0), 2)
            ts = now_iso()
            if existing:
                new_qty = int(existing["quantity"]) + 1
                gross = round(new_qty * unit_price, 2)
                self._conn.execute(
                    """
                    UPDATE order_items
                    SET quantity = ?, unit_price = ?, gross_price = ?, discount = 0.0, net_price = ?
                    WHERE id = ?
                    """,
                    (new_qty, unit_price, gross, gross, existing["id"]),
                )
            else:
                self._conn.execute(
                    """
                    INSERT INTO order_items
                    (order_id, article_id, variant_id, article_name, variant_name,
                     quantity, unit_price, gross_price, discount, net_price, tax_rate, price_type, created_at)
                    VALUES (?, ?, ?, ?, ?, 1, ?, ?, 0.0, ?, ?, ?, ?)
                    """,
                    (
                        order["id"],
                        art["id"],
                        var["id"],
                        art["name"],
                        var["name"],
                        unit_price,
                        unit_price,
                        unit_price,
                        float(art["tax_rate"] or 0.0),
                        art["price_type"] or "fixed",
                        ts,
                    ),
                )
            self._conn.execute("UPDATE orders SET updated_at = ? WHERE id = ?", (ts, order["id"]))
            self._conn.commit()
            return self.get_current_order(cash_register_id), f"{var['name']} hinzugefügt"

    def add_free_price_item(self, cash_register_id: int, article_id: int, price: float) -> Tuple[Dict[str, Any], str]:
        with self._lock:
            art = self._conn.execute("SELECT * FROM articles WHERE id = ?", (article_id,)).fetchone()
            if not art:
                raise ValueError("Artikel nicht gefunden")
            p = round(float(price), 2)
            if p < 0:
                raise ValueError("Preis darf nicht negativ sein")

            order = self._get_or_create_pending_order_unlocked(cash_register_id)
            ts = now_iso()
            # Always create a new line item for free price articles (matches web app)
            self._conn.execute(
                """
                INSERT INTO order_items
                (order_id, article_id, variant_id, article_name, variant_name,
                 quantity, unit_price, gross_price, discount, net_price, tax_rate, price_type, created_at)
                VALUES (?, ?, NULL, ?, NULL, 1, ?, ?, 0.0, ?, ?, 'free', ?)
                """,
                (
                    order["id"],
                    art["id"],
                    art["name"],
                    p,
                    p,
                    p,
                    float(art["tax_rate"] or 0.0),
                    ts,
                ),
            )
            self._conn.execute("UPDATE orders SET updated_at = ? WHERE id = ?", (ts, order["id"]))
            self._conn.commit()
            return self.get_current_order(cash_register_id), f"{art['name']} für CHF {p:.2f} hinzugefügt"

    def update_item_quantity(
        self,
        cash_register_id: int,
        item_id: int,
        change: int = 0,
        quantity: Optional[int] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            order = self._get_or_create_pending_order_unlocked(cash_register_id)
            item = self._conn.execute(
                "SELECT * FROM order_items WHERE id = ? AND order_id = ?",
                (item_id, order["id"]),
            ).fetchone()
            if not item:
                raise ValueError("Artikelposition nicht gefunden")

            if quantity is not None:
                new_qty = int(quantity)
            else:
                new_qty = int(item["quantity"]) + int(change)

            if item["price_type"] == "free" and new_qty > 1:
                new_qty = 1

            ts = now_iso()
            if new_qty > 0:
                gross = round(new_qty * float(item["unit_price"]), 2)
                disc = round(float(item["discount"] or 0.0), 2)
                net = round(max(0.0, gross - disc), 2)
                self._conn.execute(
                    "UPDATE order_items SET quantity = ?, gross_price = ?, discount = ?, net_price = ? WHERE id = ?",
                    (new_qty, gross, disc, net, item_id),
                )
            else:
                self._conn.execute("DELETE FROM order_items WHERE id = ?", (item_id,))

            rem = self._conn.execute(
                "SELECT COUNT(*) AS c FROM order_items WHERE order_id = ?", (order["id"],)
            ).fetchone()["c"]
            if rem == 0:
                self._conn.execute("UPDATE orders SET name = NULL, updated_at = ? WHERE id = ?", (ts, order["id"]))
            else:
                self._conn.execute("UPDATE orders SET updated_at = ? WHERE id = ?", (ts, order["id"]))
            self._conn.commit()
            return self.get_current_order(cash_register_id)

    def remove_item(self, cash_register_id: int, item_id: int) -> Tuple[Dict[str, Any], str]:
        with self._lock:
            order = self._get_or_create_pending_order_unlocked(cash_register_id)
            item = self._conn.execute(
                "SELECT * FROM order_items WHERE id = ? AND order_id = ?",
                (item_id, order["id"]),
            ).fetchone()
            if not item:
                raise ValueError("Artikelposition nicht gefunden")
            art_name = item["article_name"]
            ts = now_iso()
            self._conn.execute("DELETE FROM order_items WHERE id = ?", (item_id,))
            rem = self._conn.execute(
                "SELECT COUNT(*) AS c FROM order_items WHERE order_id = ?", (order["id"],)
            ).fetchone()["c"]
            if rem == 0:
                self._conn.execute("UPDATE orders SET name = NULL, updated_at = ? WHERE id = ?", (ts, order["id"]))
            else:
                self._conn.execute("UPDATE orders SET updated_at = ? WHERE id = ?", (ts, order["id"]))
            self._conn.commit()
            return self.get_current_order(cash_register_id), f"{art_name} entfernt"

    def update_item_discount(
        self,
        cash_register_id: int,
        item_id: int,
        discount_value: float,
        discount_type: str,
    ) -> Tuple[Dict[str, Any], str]:
        with self._lock:
            order = self._get_or_create_pending_order_unlocked(cash_register_id)
            item = self._conn.execute(
                "SELECT * FROM order_items WHERE id = ? AND order_id = ?",
                (item_id, order["id"]),
            ).fetchone()
            if not item:
                raise ValueError("Artikelposition nicht gefunden")

            gross = round(float(item["gross_price"] or (int(item["quantity"]) * float(item["unit_price"]))), 2)
            val = float(discount_value or 0.0)
            if discount_type == "percent":
                disc_amt = round(gross * (val / 100.0), 2)
            else:
                disc_amt = val

            disc_amt = min(disc_amt, gross)
            disc_amt = max(disc_amt, 0.0)
            net_price = round_chf_05(gross - disc_amt)
            disc_amt = round(gross - net_price, 2)

            self._conn.execute(
                "UPDATE order_items SET gross_price = ?, discount = ?, net_price = ? WHERE id = ?",
                (gross, disc_amt, net_price, item_id),
            )
            self._conn.execute("UPDATE orders SET updated_at = ? WHERE id = ?", (now_iso(), order["id"]))
            self._conn.commit()
            return self.get_current_order(cash_register_id), f"Rabatt für {item['article_name']} aktualisiert"

    def park_order(
        self,
        cash_register_id: int,
        *,
        name: Optional[str] = None,
        target_order_id: Optional[int] = None,
    ) -> Tuple[Dict[str, Any], str]:
        with self._lock:
            order = self._get_or_create_pending_order_unlocked(cash_register_id)
            items = self._conn.execute(
                "SELECT * FROM order_items WHERE order_id = ? ORDER BY id ASC", (order["id"],)
            ).fetchall()
            if not items:
                raise ValueError("Leere Bestellung kann nicht parkiert werden.")

            ts = now_iso()
            if target_order_id is not None:
                target = self._conn.execute(
                    "SELECT * FROM orders WHERE id = ? AND cash_register_id = ? AND status = 'parked'",
                    (int(target_order_id), cash_register_id),
                ).fetchone()
                if not target:
                    raise ValueError("Ziel-Bestellung nicht gefunden.")

                cur = self._conn.cursor()
                cur.execute("BEGIN")
                try:
                    for item in items:
                        if item["price_type"] == "free":
                            cur.execute("UPDATE order_items SET order_id = ? WHERE id = ?", (target["id"], item["id"]))
                        else:
                            if item["variant_id"] is None:
                                existing = cur.execute(
                                    "SELECT * FROM order_items WHERE order_id = ? AND article_id = ? AND variant_id IS NULL LIMIT 1",
                                    (target["id"], item["article_id"]),
                                ).fetchone()
                            else:
                                existing = cur.execute(
                                    "SELECT * FROM order_items WHERE order_id = ? AND article_id = ? AND variant_id = ? LIMIT 1",
                                    (target["id"], item["article_id"], item["variant_id"]),
                                ).fetchone()

                            if existing:
                                new_qty = int(existing["quantity"]) + int(item["quantity"])
                                gross = round(new_qty * float(existing["unit_price"]), 2)
                                disc = round(float(existing["discount"] or 0.0) + float(item["discount"] or 0.0), 2)
                                net = round(gross - disc, 2)
                                cur.execute(
                                    "UPDATE order_items SET quantity = ?, gross_price = ?, discount = ?, net_price = ? WHERE id = ?",
                                    (new_qty, gross, disc, net, existing["id"]),
                                )
                                cur.execute("DELETE FROM order_items WHERE id = ?", (item["id"],))
                            else:
                                cur.execute(
                                    "UPDATE order_items SET order_id = ? WHERE id = ?",
                                    (target["id"], item["id"]),
                                )

                    if order["id"] != target["id"]:
                        cur.execute("DELETE FROM orders WHERE id = ?", (order["id"],))
                    cur.execute(
                        "UPDATE orders SET status = 'pending', updated_at = ? WHERE id = ?",
                        (ts, target["id"]),
                    )
                    self._conn.commit()
                except Exception:
                    self._conn.rollback()
                    raise
                return self.get_current_order(cash_register_id), f"Artikel zu '{target['name']}' hinzugefügt."

            reg = self.get_primary_register()
            reg_name = reg["name"] if reg else "Kasse"
            clean_name = (name or "").strip() or f"{reg_name} - {datetime.now().strftime('%d.%m.%Y %H:%M')}"
            self._conn.execute(
                "UPDATE orders SET status = 'parked', name = ?, updated_at = ? WHERE id = ?",
                (clean_name, ts, order["id"]),
            )
            self._conn.commit()
            return self.get_current_order(cash_register_id), f"Bestellung als '{clean_name}' parkiert"

    def restore_order(self, cash_register_id: int, order_id: int) -> Tuple[Dict[str, Any], str]:
        with self._lock:
            current = self._get_or_create_pending_order_unlocked(cash_register_id)
            curr_cnt = self._conn.execute(
                "SELECT COUNT(*) AS c FROM order_items WHERE order_id = ?", (current["id"],)
            ).fetchone()["c"]
            if curr_cnt > 0:
                raise ValueError("Aktuelle Bestellung ist nicht leer. Bitte zuerst leeren oder parkieren.")

            target = self._conn.execute(
                "SELECT * FROM orders WHERE id = ? AND cash_register_id = ? AND status = 'parked'",
                (int(order_id), cash_register_id),
            ).fetchone()
            if not target:
                raise ValueError("Parkierte Bestellung nicht gefunden.")

            self._conn.execute("DELETE FROM orders WHERE id = ?", (current["id"],))
            self._conn.execute(
                "UPDATE orders SET status = 'pending', updated_at = ? WHERE id = ?",
                (now_iso(), target["id"]),
            )
            self._conn.commit()
            return self.get_current_order(cash_register_id), f"Bestellung '{target['name']}' wiederhergestellt."

    def delete_parked_order(self, cash_register_id: int, order_id: int) -> str:
        with self._lock:
            target = self._conn.execute(
                "SELECT * FROM orders WHERE id = ? AND cash_register_id = ? AND status = 'parked'",
                (int(order_id), cash_register_id),
            ).fetchone()
            if not target:
                raise ValueError("Parkierte Bestellung nicht gefunden.")

            name = target["name"] or f"#{target['id']}"
            cur = self._conn.cursor()
            cur.execute("BEGIN")
            try:
                cur.execute("DELETE FROM order_items WHERE order_id = ?", (target["id"],))
                cur.execute("DELETE FROM orders WHERE id = ?", (target["id"],))
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            return f"Zurückgestellte Bestellung '{name}' wurde gelöscht."

    # ------------------------------------------------------------------
    # Checkout & Payment Calculation
    # ------------------------------------------------------------------
    def compute_checkout_preview(
        self,
        cash_register_id: int,
        *,
        discount_value: float = 0.0,
        discount_type: str = "fixed",
        voucher_amount: float = 0.0,
    ) -> Dict[str, Any]:
        """Compute exact final total and card_amount matching PosController#process_payment."""
        with self._lock:
            order = self._get_or_create_pending_order_unlocked(cash_register_id)
            items = [
                dict(r)
                for r in self._conn.execute(
                    "SELECT * FROM order_items WHERE order_id = ? ORDER BY created_at ASC, id ASC",
                    (order["id"],),
                ).fetchall()
            ]
            if not items:
                raise ValueError("Warenkorb ist leer")

            total_gross = sum(int(i["quantity"]) * float(i["unit_price"]) for i in items)
            d_val = float(discount_value or 0.0)
            effective_percent = 0.0
            if d_val > 0 and total_gross > 0:
                if discount_type == "percent":
                    effective_percent = d_val
                elif discount_type == "fixed":
                    effective_percent = (d_val / total_gross) * 100.0

            computed_items = []
            for item in items:
                gross = round(int(item["quantity"]) * float(item["unit_price"]), 2)
                if effective_percent > 0:
                    d_amt = round(gross * (effective_percent / 100.0), 2)
                    net = round(gross - d_amt, 2)
                else:
                    d_amt = round(float(item["discount"] or 0.0), 2)
                    net = round(float(item["net_price"] if item["net_price"] is not None else gross - d_amt), 2)
                computed_items.append({**item, "gross_price": gross, "discount": d_amt, "net_price": net})

            current_total = round(sum(i["net_price"] for i in computed_items), 2)
            rounded_total = round_chf_05(current_total)
            rounding_diff = round(rounded_total - current_total, 4)
            if abs(rounding_diff) > 0.001 and computed_items:
                computed_items[0]["discount"] = round(computed_items[0]["discount"] - rounding_diff, 2)
                computed_items[0]["net_price"] = round(computed_items[0]["net_price"] + rounding_diff, 2)

            discount_amount = round(sum(i["discount"] for i in computed_items), 2)
            final_total = round(sum(i["net_price"] for i in computed_items), 2)
            v_amt = round(float(voucher_amount or 0.0), 2)
            to_pay = round(max(final_total - v_amt, 0.0), 2)

            return {
                "order_id": order["id"],
                "order_name": order.get("name"),
                "items": computed_items,
                "total_gross": round(total_gross, 2),
                "discount_amount": discount_amount,
                "final_total": final_total,
                "voucher_amount": v_amt,
                "to_pay": to_pay,
            }

    def complete_payment(
        self,
        cash_register_id: int,
        *,
        user_name: str,
        payment_method: str,
        discount_value: float = 0.0,
        discount_type: str = "fixed",
        voucher_amount: float = 0.0,
        voucher_code: str = "",
        amount_tendered: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Atomically complete an order locally and enqueue it for server sync."""
        with self._lock:
            reg = self.get_primary_register()
            if not reg or int(reg["id"]) != int(cash_register_id):
                raise ValueError("Kasse nicht gefunden")

            preview = self.compute_checkout_preview(
                cash_register_id,
                discount_value=discount_value,
                discount_type=discount_type,
                voucher_amount=voucher_amount,
            )
            order_id = preview["order_id"]
            computed_items = preview["items"]
            final_total = preview["final_total"]
            discount_amount = preview["discount_amount"]
            v_amt = preview["voucher_amount"]
            v_code = (voucher_code or "").strip()
            to_pay = preview["to_pay"]

            voucher_parts = []
            if v_code:
                voucher_parts.append(v_code)
            if v_amt > 0:
                voucher_parts.append(f"Betrag: CHF {v_amt:.2f}")
            voucher_info = " - ".join(voucher_parts)

            if payment_method == "cash" and amount_tendered is not None and str(amount_tendered).strip() != "":
                tendered = round(float(str(amount_tendered).replace(",", ".")), 2)
            else:
                tendered = to_pay
            change = round(max(tendered - to_pay, 0.0), 2) if payment_method == "cash" else 0.0

            if payment_method == "cash" and tendered + 0.001 < to_pay:
                raise ValueError("Betrag ist weniger als das Total!")

            ts = now_iso()
            client_uuid = str(uuid.uuid4())

            cur = self._conn.cursor()
            cur.execute("BEGIN")
            try:
                for item in computed_items:
                    cur.execute(
                        "UPDATE order_items SET gross_price = ?, discount = ?, net_price = ? WHERE id = ?",
                        (item["gross_price"], item["discount"], item["net_price"], item["id"]),
                    )

                cur.execute(
                    """
                    UPDATE orders
                    SET client_uuid = ?, status = 'completed', total_amount = ?, discount = ?,
                        voucher = ?, voucher_code = ?, voucher_amount = ?, payment_method = ?,
                        amount_tendered = ?, change_amount = ?, user_name = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        client_uuid,
                        final_total,
                        discount_amount,
                        voucher_info,
                        v_code,
                        v_amt,
                        payment_method,
                        tendered,
                        change,
                        user_name,
                        ts,
                        order_id,
                    ),
                )

                if payment_method == "cash":
                    cash_paid = round(max(final_total - v_amt, 0.0), 2)
                    new_balance = round(float(reg["amount"] or 0.0) + cash_paid, 2)
                    cur.execute(
                        "UPDATE cash_registers SET amount = ? WHERE id = ?",
                        (new_balance, cash_register_id),
                    )

                sync_payload = {
                    "name": preview["order_name"],
                    "payment_method": payment_method,
                    "voucher": voucher_info,
                    "voucher_code": v_code,
                    "voucher_amount": v_amt,
                    "user_name": user_name,
                    "items": [
                        {
                            "article_id": int(i["article_id"]),
                            "variant_id": i["variant_id"],
                            "quantity": int(i["quantity"]),
                            "unit_price": round(float(i["unit_price"]), 2),
                            "gross_price": round(float(i["gross_price"]), 2),
                            "discount": round(float(i["discount"]), 2),
                            "net_price": round(float(i["net_price"]), 2),
                        }
                        for i in computed_items
                    ],
                }
                cur.execute(
                    """
                    INSERT INTO sync_queue (client_uuid, cash_register_id, event_type, occurred_at, payload_json, status, created_at)
                    VALUES (?, ?, 'order', ?, ?, 'pending', ?)
                    """,
                    (client_uuid, cash_register_id, ts, json.dumps(sync_payload), ts),
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

            receipt_data = self.build_receipt_data_for_order(order_id)
            notice_msg = "Transaktion abgeschlossen!"
            if payment_method == "cash" and change > 0:
                notice_msg += f" Rückgeld: CHF {change:.2f}"

            return {
                "order_id": order_id,
                "client_uuid": client_uuid,
                "result_message": notice_msg,
                "change": change,
                "to_pay": to_pay,
                "receipt_data": receipt_data,
            }

    def build_receipt_data_for_order(
        self,
        order_id: int,
        *,
        payment_method_override: Optional[str] = None,
        fallback_cashier: str = "",
    ) -> Dict[str, Any]:
        with self._lock:
            order = self._conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
            if not order:
                raise ValueError("Bestellung nicht gefunden")
            reg = self._conn.execute(
                "SELECT name FROM cash_registers WHERE id = ?", (order["cash_register_id"],)
            ).fetchone()
            items = self._conn.execute(
                "SELECT * FROM order_items WHERE order_id = ? ORDER BY id ASC", (order_id,)
            ).fetchall()

            receipt_items = []
            for item in items:
                gross = round(float(item["gross_price"] or (int(item["quantity"]) * float(item["unit_price"]))), 2)
                disc = round(float(item["discount"] or 0.0), 2)
                net = round(float(item["net_price"] if item["net_price"] is not None else gross - disc), 2)
                receipt_items.append(
                    {
                        "name": item["article_name"],
                        "variant": item["variant_name"],
                        "quantity": int(item["quantity"]),
                        "unit_price": round(float(item["unit_price"]), 2),
                        "gross_price": gross,
                        "discount": disc,
                        "total_amount": net,
                        "tax_code": float(item["tax_rate"] or 0.0),
                    }
                )

            subtotal = round(sum(i["gross_price"] for i in receipt_items), 2)
            items_discount = round(sum(i["discount"] for i in receipt_items), 2)
            items_net = round(sum(i["total_amount"] for i in receipt_items), 2)
            is_parked = (order["status"] or "") == "parked"

            if is_parked:
                total_discount = items_discount
                v_amt = 0.0
                voucher_code = ""
                to_pay = items_net
                tendered = to_pay
                change = 0.0
                ts_display = format_display_timestamp(now_iso())
                payment_method = (payment_method_override or "").strip() or order["payment_method"] or "rechnung"
            else:
                total_discount = round(float(order["discount"] or items_discount), 2)
                v_amt = round(float(order["voucher_amount"] or 0.0), 2)
                voucher_code = order["voucher_code"] or ""
                net_total = round(float(order["total_amount"] or items_net), 2)
                to_pay = round(max(net_total - v_amt, 0.0), 2)
                tendered = round(float(order["amount_tendered"] or to_pay), 2)
                change = round(float(order["change_amount"] or max(tendered - to_pay, 0.0)), 2)
                ts_display = format_display_timestamp(order["updated_at"] or order["created_at"])
                payment_method = (payment_method_override or "").strip() or order["payment_method"] or "cash"

            return {
                "order_id": order["server_id"] or order["id"],
                "order_name": order["name"],
                "cash_register": reg["name"] if reg else "Kasse",
                "cashier": order["user_name"] or fallback_cashier or "",
                "timestamp": ts_display,
                "currency": "CHF",
                "payment_method": payment_method,
                "subtotal": subtotal,
                "total_discount": total_discount,
                "voucher_amount": v_amt,
                "voucher_code": voucher_code,
                "total_amount": to_pay,
                "amount_tendered": tendered,
                "change": change,
                "items": receipt_items,
            }

    # ------------------------------------------------------------------
    # Cash Withdrawal, Transfer & Kassensturz
    # ------------------------------------------------------------------
    def record_withdrawal(
        self,
        cash_register_id: int,
        *,
        user_name: str,
        amount: float,
        reason: str = "",
        target_register_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            amt = round(float(amount or 0.0), 2)
            if amt <= 0:
                raise ValueError("Bitte geben Sie einen gültigen Betrag grösser als 0 ein.")

            reg = self.get_primary_register()
            if not reg or int(reg["id"]) != int(cash_register_id):
                raise ValueError("Kasse nicht gefunden")

            current_balance = round(float(reg["amount"] or 0.0), 2)
            if amt > current_balance + 0.001:
                if target_register_id is not None:
                    raise ValueError("Es kann nicht mehr als der aktuelle Kassenbestand übertragen werden.")
                raise ValueError(
                    f"Es kann nicht mehr als der aktuelle Kassenbestand (CHF {current_balance:.2f}) entnommen werden."
                )

            ts = now_iso()
            display_ts = format_display_timestamp(ts)
            client_uuid = str(uuid.uuid4())
            new_balance = round(current_balance - amt, 2)

            if target_register_id is not None:
                target = self._conn.execute(
                    "SELECT id, name FROM cash_registers WHERE id = ?", (int(target_register_id),)
                ).fetchone()
                if not target:
                    raise ValueError("Ziel-Kasse nicht gefunden.")

                cur = self._conn.cursor()
                cur.execute("BEGIN")
                try:
                    cur.execute(
                        "UPDATE cash_registers SET amount = ? WHERE id = ?",
                        (new_balance, cash_register_id),
                    )
                    cur.execute(
                        """
                        INSERT INTO transactions
                        (client_uuid, cash_register_id, transaction_type, amount, description, user_name, created_at)
                        VALUES (?, ?, 'transfer to', ?, ?, ?, ?)
                        """,
                        (
                            f"{client_uuid}:out",
                            cash_register_id,
                            amt,
                            f"Transfer nach {target['name']}",
                            user_name,
                            ts,
                        ),
                    )
                    tx_id = cur.lastrowid
                    payload = {
                        "amount": amt,
                        "target_register_id": int(target["id"]),
                        "target_register_name": target["name"],
                        "user_name": user_name,
                    }
                    cur.execute(
                        """
                        INSERT INTO sync_queue (client_uuid, cash_register_id, event_type, occurred_at, payload_json, status, created_at)
                        VALUES (?, ?, 'transfer', ?, ?, 'pending', ?)
                        """,
                        (client_uuid, cash_register_id, ts, json.dumps(payload), ts),
                    )
                    self._conn.commit()
                except Exception:
                    self._conn.rollback()
                    raise

                clean_transfer_reason = (reason or "").strip()
                default_transfer_reason = f"Nach {target['name']} verschieben"
                if clean_transfer_reason and clean_transfer_reason != default_transfer_reason:
                    slip_reason = f"Transfer nach {target['name']} ({clean_transfer_reason})"
                else:
                    slip_reason = f"Transfer nach {target['name']}"

                receipt_data = {
                    "type": "withdrawal",
                    "title": "BARGELD TRANSFER",
                    "cash_register": reg["name"],
                    "user": user_name,
                    "timestamp": display_ts,
                    "currency": "CHF",
                    "amount": amt,
                    "reason": slip_reason,
                }
                return {
                    "transaction_id": tx_id,
                    "client_uuid": client_uuid,
                    "new_balance": new_balance,
                    "message": f"CHF {amt:.2f} erfolgreich an {target['name']} übertragen.",
                    "receipt_data": receipt_data,
                }

            clean_reason = (reason or "").strip()
            if not clean_reason:
                raise ValueError("Bitte geben Sie einen Grund an.")

            cur = self._conn.cursor()
            cur.execute("BEGIN")
            try:
                cur.execute(
                    "UPDATE cash_registers SET amount = ? WHERE id = ?",
                    (new_balance, cash_register_id),
                )
                cur.execute(
                    """
                    INSERT INTO transactions
                    (client_uuid, cash_register_id, transaction_type, amount, description, user_name, created_at)
                    VALUES (?, ?, 'removal', ?, ?, ?, ?)
                    """,
                    (client_uuid, cash_register_id, amt, clean_reason, user_name, ts),
                )
                tx_id = cur.lastrowid
                payload = {
                    "amount": amt,
                    "reason": clean_reason,
                    "user_name": user_name,
                }
                cur.execute(
                    """
                    INSERT INTO sync_queue (client_uuid, cash_register_id, event_type, occurred_at, payload_json, status, created_at)
                    VALUES (?, ?, 'withdrawal', ?, ?, 'pending', ?)
                    """,
                    (client_uuid, cash_register_id, ts, json.dumps(payload), ts),
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

            receipt_data = {
                "type": "withdrawal",
                "title": "BARGELD ENTNAHME",
                "cash_register": reg["name"],
                "user": user_name,
                "timestamp": display_ts,
                "currency": "CHF",
                "amount": amt,
                "reason": clean_reason,
            }
            return {
                "transaction_id": tx_id,
                "client_uuid": client_uuid,
                "new_balance": new_balance,
                "message": f"CHF {amt:.2f} erfolgreich entnommen.",
                "receipt_data": receipt_data,
            }

    def record_cash_count(
        self,
        cash_register_id: int,
        *,
        user_name: str,
        total_counted: float,
    ) -> Dict[str, Any]:
        with self._lock:
            counted = round(float(total_counted or 0.0), 2)
            if counted < 0:
                raise ValueError("Gezählter Betrag darf nicht negativ sein.")

            reg = self.get_primary_register()
            if not reg or int(reg["id"]) != int(cash_register_id):
                raise ValueError("Kasse nicht gefunden")

            expected = round(float(reg["amount"] or 0.0), 2)
            diff = round(counted - expected, 2)
            has_difference = abs(diff) >= 0.005
            ts = now_iso()
            display_ts = format_display_timestamp(ts)
            client_uuid = str(uuid.uuid4())

            cur = self._conn.cursor()
            cur.execute("BEGIN")
            try:
                cur.execute(
                    "UPDATE cash_registers SET amount = ? WHERE id = ?",
                    (counted, cash_register_id),
                )
                cur.execute(
                    """
                    INSERT INTO transactions
                    (client_uuid, cash_register_id, transaction_type, amount, description, user_name, created_at)
                    VALUES (?, ?, 'reconciliation', ?, 'Kassensturz', ?, ?)
                    """,
                    (client_uuid, cash_register_id, diff, user_name, ts),
                )
                tx_id = cur.lastrowid
                payload = {
                    "total_counted": counted,
                    "expected_amount": expected,
                    "difference": diff,
                    "user_name": user_name,
                }
                cur.execute(
                    """
                    INSERT INTO sync_queue (client_uuid, cash_register_id, event_type, occurred_at, payload_json, status, created_at)
                    VALUES (?, ?, 'cash_count', ?, ?, 'pending', ?)
                    """,
                    (client_uuid, cash_register_id, ts, json.dumps(payload), ts),
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

            receipt_data = None
            if has_difference:
                receipt_data = {
                    "type": "cash_count",
                    "title": "KASSENSTURZ DIFFERENZ",
                    "cash_register": reg["name"],
                    "user": user_name,
                    "timestamp": display_ts,
                    "currency": "CHF",
                    "expected_amount": expected,
                    "counted_amount": counted,
                    "difference": diff,
                    "reason": (
                        "Kassensturz Differenz (Fehlbetrag)"
                        if diff < 0
                        else "Kassensturz Differenz (Überschuss)"
                    ),
                }

            return {
                "transaction_id": tx_id,
                "client_uuid": client_uuid,
                "expected_amount": expected,
                "counted_amount": counted,
                "new_balance": counted,
                "difference": diff,
                "has_difference": has_difference,
                "receipt_data": receipt_data,
                "message": f"Kassensturz erfolgreich verbucht. Neuer Stand: CHF {counted:.2f}",
            }

    def build_slip_data_for_transaction(
        self, transaction_id: int, balance_after: Optional[float] = None
    ) -> Dict[str, Any]:
        with self._lock:
            tx = self._conn.execute(
                "SELECT * FROM transactions WHERE id = ?", (transaction_id,)
            ).fetchone()
            if not tx:
                raise ValueError("Transaktion nicht gefunden")
            reg = self._conn.execute(
                "SELECT name FROM cash_registers WHERE id = ?", (tx["cash_register_id"],)
            ).fetchone()
            reg_name = reg["name"] if reg else "Kasse"
            ts = format_display_timestamp(tx["created_at"])
            user = tx["user_name"] or ""
            tx_type = tx["transaction_type"] or ""

            if tx_type in {"removal", "transfer to"}:
                return {
                    "type": "withdrawal",
                    "title": "BARGELD TRANSFER" if tx_type == "transfer to" else "BARGELD ENTNAHME",
                    "cash_register": reg_name,
                    "user": user,
                    "timestamp": ts,
                    "currency": "CHF",
                    "amount": round(float(tx["amount"] or 0.0), 2),
                    "reason": tx["description"] or "",
                }
            if tx_type == "reconciliation":
                diff = round(float(tx["amount"] or 0.0), 2)
                slip: Dict[str, Any] = {
                    "type": "cash_count",
                    "title": "KASSENSTURZ DIFFERENZ",
                    "cash_register": reg_name,
                    "user": user,
                    "timestamp": ts,
                    "currency": "CHF",
                    "difference": diff,
                    "reason": (
                        "Kassensturz Differenz (Fehlbetrag)"
                        if diff < 0
                        else ("Kassensturz Differenz (Überschuss)" if diff > 0 else "Kassensturz")
                    ),
                }
                if balance_after is not None:
                    counted = round(float(balance_after), 2)
                    expected = round(counted - diff, 2)
                    slip["expected_amount"] = expected
                    slip["counted_amount"] = counted
                return slip

            raise ValueError("Für diese Transaktion kann kein Beleg gedruckt werden.")

    # ------------------------------------------------------------------
    # Transactions History (Matches CashRegistersController#transactions)
    # ------------------------------------------------------------------
    def get_transactions_history(self, cash_register_id: int) -> List[Dict[str, Any]]:
        with self._lock:
            reg = self.get_primary_register()
            current_balance = round(float(reg["amount"] or 0.0), 2) if reg else 0.0

            orders = self._conn.execute(
                "SELECT * FROM orders WHERE cash_register_id = ? AND status = 'completed'",
                (cash_register_id,),
            ).fetchall()
            txs = self._conn.execute(
                "SELECT * FROM transactions WHERE cash_register_id = ?",
                (cash_register_id,),
            ).fetchall()

            timeline = []
            for o in orders:
                od = dict(o)
                items = [
                    dict(r)
                    for r in self._conn.execute(
                        "SELECT article_name, variant_name, quantity FROM order_items WHERE order_id = ? ORDER BY id ASC",
                        (od["id"],),
                    ).fetchall()
                ]
                od["items"] = items
                ts = od.get("updated_at") or od.get("created_at")
                timeline.append({"type": "order", "obj": od, "timestamp": ts, "sort_key": parse_sort_key(ts)})

            for t in txs:
                td = dict(t)
                ts = td.get("created_at")
                timeline.append({"type": "transaction", "obj": td, "timestamp": ts, "sort_key": parse_sort_key(ts)})

            timeline.sort(key=lambda x: (x["sort_key"], x["obj"]["id"]), reverse=True)

            rows = []
            for entry in timeline:
                obj = entry["obj"]
                ts = entry["timestamp"]
                if entry["type"] == "order":
                    total_amount = round(float(obj.get("total_amount") or 0.0), 2)
                    discount = round(float(obj.get("discount") or 0.0), 2)
                    voucher_amt = round(float(obj.get("voucher_amount") or 0.0), 2)
                    subtotal = round(total_amount + discount, 2)
                    net_paid = round(max(total_amount - voucher_amt, 0.0), 2)
                    total_qty = sum(int(i["quantity"]) for i in obj["items"])
                    summary = ", ".join(f"{i['quantity']}x {i['article_name']}" for i in obj["items"])
                    pm = (obj.get("payment_method") or "-").capitalize()
                    exported_to_bexio = bool(obj.get("exported_to_bexio"))
                    rows.append(
                        {
                            "type": "order",
                            "id": obj["id"],
                            "server_id": obj.get("server_id"),
                            "client_uuid": obj.get("client_uuid"),
                            "day_key": extract_day_key(ts),
                            "time_label": format_time_label(ts),
                            "display_type": pm,
                            "payment_method": obj.get("payment_method") or "",
                            "user_name": obj.get("user_name") or "",
                            "details_prefix": f"{total_qty} Stk:",
                            "details": summary,
                            "subtotal": subtotal,
                            "discount": discount,
                            "voucher_amount": voucher_amt,
                            "net_amount": net_paid,
                            "balance": round(current_balance, 2),
                            "synced": bool(obj.get("synced_at") or obj.get("server_id")),
                            "exported_to_bexio": exported_to_bexio,
                            "can_delete": not exported_to_bexio,
                        }
                    )
                    if obj.get("payment_method") == "cash":
                        current_balance = round(current_balance - net_paid, 2)
                else:
                    tx_type = obj.get("transaction_type") or ""
                    amt = round(float(obj.get("amount") or 0.0), 2)
                    type_labels = {
                        "removal": "Entnahme",
                        "reconciliation": "Kassensturz",
                        "transfer to": "Transfer nach",
                        "transfer from": "Transfer von",
                    }
                    display_type = type_labels.get(tx_type, tx_type.title())
                    if tx_type in {"removal", "transfer to"}:
                        display_amt = -amt
                    else:
                        display_amt = amt

                    exported_to_bexio = bool(obj.get("exported_to_bexio"))
                    rows.append(
                        {
                            "type": "transaction",
                            "id": obj["id"],
                            "server_id": obj.get("server_id"),
                            "client_uuid": obj.get("client_uuid"),
                            "day_key": extract_day_key(ts),
                            "time_label": format_time_label(ts),
                            "display_type": display_type,
                            "transaction_type": tx_type,
                            "user_name": obj.get("user_name") or "",
                            "details_prefix": "",
                            "details": obj.get("description") or "",
                            "subtotal": None,
                            "discount": None,
                            "voucher_amount": None,
                            "net_amount": round(display_amt, 2),
                            "balance": round(current_balance, 2),
                            "synced": bool(obj.get("synced_at") or obj.get("server_id")),
                            "exported_to_bexio": exported_to_bexio,
                            "can_delete": (tx_type == "removal" and not exported_to_bexio),
                        }
                    )
                    if tx_type in {"removal", "transfer to"}:
                        current_balance = round(current_balance + amt, 2)
                    elif tx_type in {"reconciliation", "transfer from", "addition"}:
                        current_balance = round(current_balance - amt, 2)

            # Group by day preserving DESC order
            grouped: List[Dict[str, Any]] = []
            by_day: Dict[str, Dict[str, Any]] = {}
            for r in rows:
                dk = r["day_key"]
                if dk not in by_day:
                    group = {"day_key": dk, "day_label": format_day_label(dk), "rows": []}
                    by_day[dk] = group
                    grouped.append(group)
                by_day[dk]["rows"].append(r)
            return grouped

    # ------------------------------------------------------------------
    # Undo / Delete Completed Order or Removal Transaction
    # ------------------------------------------------------------------
    def get_undo_target(self, cash_register_id: int, target_type: str, local_id: int) -> Dict[str, Any]:
        with self._lock:
            if target_type == "order":
                row = self._conn.execute(
                    "SELECT * FROM orders WHERE id = ? AND cash_register_id = ? AND status = 'completed'",
                    (local_id, cash_register_id),
                ).fetchone()
                if not row:
                    raise ValueError("Bestellung nicht gefunden.")
                d = dict(row)
                if d.get("exported_to_bexio"):
                    raise ValueError("Diese Bestellung wurde bereits nach Bexio exportiert und kann nicht gelöscht werden.")
            elif target_type == "transaction":
                row = self._conn.execute(
                    "SELECT * FROM transactions WHERE id = ? AND cash_register_id = ?",
                    (local_id, cash_register_id),
                ).fetchone()
                if not row:
                    raise ValueError("Transaktion nicht gefunden.")
                d = dict(row)
                if d.get("transaction_type") != "removal":
                    raise ValueError("Dieser Transaktionstyp kann nicht rückgängig gemacht werden.")
                if d.get("exported_to_bexio"):
                    raise ValueError("Diese Transaktion wurde bereits nach Bexio exportiert und kann nicht gelöscht werden.")
            else:
                raise ValueError(f"Ungültiger Typ: {target_type}")

            c_uuid = d.get("client_uuid")
            has_pending_sync = False
            if c_uuid:
                pending_row = self._conn.execute(
                    "SELECT id FROM sync_queue WHERE client_uuid = ? AND status != 'synced' LIMIT 1",
                    (c_uuid,),
                ).fetchone()
                has_pending_sync = pending_row is not None
            d["has_pending_sync"] = has_pending_sync
            return d

    def mark_exported_to_bexio(self, target_type: str, local_id: int) -> None:
        table = "orders" if target_type == "order" else "transactions"
        with self._lock:
            self._conn.execute(f"UPDATE {table} SET exported_to_bexio = 1 WHERE id = ?", (local_id,))
            self._conn.commit()

    def undo_local_entry(
        self,
        cash_register_id: int,
        target_type: str,
        local_id: int,
        *,
        server_already_undone: bool = False,
        authoritative_balance: Optional[float] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            reg = self.get_primary_register()
            if not reg or int(reg["id"]) != int(cash_register_id):
                raise ValueError("Kasse nicht gefunden")

            target = self.get_undo_target(cash_register_id, target_type, local_id)
            current_balance = round(float(reg["amount"] or 0.0), 2)

            if target_type == "order":
                if (target.get("payment_method") or "") == "cash":
                    total_amt = float(target.get("total_amount") or 0.0)
                    voucher_amt = float(target.get("voucher_amount") or 0.0)
                    cash_paid = max(round(total_amt - voucher_amt, 2), 0.0)
                    delta = -cash_paid
                else:
                    delta = 0.0
                success_msg = "Bestellung wurde erfolgreich rückgängig gemacht."
            else:
                delta = round(float(target.get("amount") or 0.0), 2)
                success_msg = "Transaktion wurde erfolgreich rückgängig gemacht."

            c_uuid = target.get("client_uuid")
            was_unsynced_local = bool(target.get("has_pending_sync"))
            ts = now_iso()

            cur = self._conn.cursor()
            cur.execute("BEGIN")
            try:
                if was_unsynced_local and c_uuid:
                    cur.execute(
                        "DELETE FROM sync_queue WHERE client_uuid = ? AND status != 'synced'",
                        (c_uuid,),
                    )
                elif not server_already_undone:
                    undo_uuid = str(uuid.uuid4())
                    event_type = "undo_order" if target_type == "order" else "undo_transaction"
                    payload = {
                        "target_server_id": target.get("server_id"),
                        "target_client_uuid": c_uuid,
                    }
                    cur.execute(
                        """
                        INSERT INTO sync_queue (client_uuid, cash_register_id, event_type, occurred_at, payload_json, status, created_at)
                        VALUES (?, ?, ?, ?, ?, 'pending', ?)
                        """,
                        (undo_uuid, cash_register_id, event_type, ts, json.dumps(payload), ts),
                    )

                if target_type == "order":
                    cur.execute("DELETE FROM orders WHERE id = ?", (local_id,))
                else:
                    cur.execute("DELETE FROM transactions WHERE id = ?", (local_id,))

                remaining_pending = int(
                    cur.execute("SELECT COUNT(*) AS c FROM sync_queue WHERE status != 'synced'").fetchone()["c"]
                )
                if authoritative_balance is not None and remaining_pending == 0:
                    new_balance = round(float(authoritative_balance), 2)
                else:
                    new_balance = round(current_balance + delta, 2)

                cur.execute(
                    "UPDATE cash_registers SET amount = ? WHERE id = ?",
                    (new_balance, cash_register_id),
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

            return {"new_balance": new_balance, "message": success_msg}

    # ------------------------------------------------------------------
    # Sync Queue Helpers
    # ------------------------------------------------------------------
    def get_pending_sync_events(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM sync_queue
                WHERE status != 'synced'
                ORDER BY id ASC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["payload"] = json.loads(d["payload_json"])
                out.append(d)
            return out

    def count_pending_sync_events(self) -> int:
        with self._lock:
            return int(
                self._conn.execute(
                    "SELECT COUNT(*) AS c FROM sync_queue WHERE status != 'synced'"
                ).fetchone()["c"]
            )

    def mark_sync_event_synced(self, client_uuid: str, server_id: Optional[int] = None) -> None:
        with self._lock:
            ts = now_iso()
            self._conn.execute(
                """
                UPDATE sync_queue
                SET status = 'synced', synced_at = ?, last_error = ''
                WHERE client_uuid = ?
                """,
                (ts, client_uuid),
            )
            self._conn.execute(
                "UPDATE orders SET server_id = COALESCE(server_id, ?), synced_at = ? WHERE client_uuid = ?",
                (server_id, ts, client_uuid),
            )
            self._conn.execute(
                "UPDATE transactions SET server_id = COALESCE(server_id, ?), synced_at = ? WHERE client_uuid = ? OR client_uuid = ?",
                (server_id, ts, client_uuid, f"{client_uuid}:out"),
            )
            self._conn.commit()

    def mark_sync_event_error(self, client_uuid: str, error_msg: str) -> None:
        with self._lock:
            self._conn.execute(
                """
                UPDATE sync_queue
                SET status = 'error', attempts = attempts + 1, last_error = ?
                WHERE client_uuid = ?
                """,
                (str(error_msg)[:500], client_uuid),
            )
            self._conn.commit()

    def set_primary_register_amount(self, amount: float) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE cash_registers SET amount = ? WHERE is_primary = 1",
                (round(float(amount), 2),),
            )
            self._conn.commit()
