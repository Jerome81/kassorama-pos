"""Comprehensive unit and integration tests for Kassorama POS."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import requests

from kassorama_pos.config import PosConfig
from kassorama_pos.db import PosDatabase, round_chf_05
from kassorama_pos.server import LocalPosServer, PosAppContext
from kassorama_pos.sync import SyncManager


SAMPLE_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


class MockKassoramaServer:
    """In-memory fake Kassorama Rails API + Printorama + Terminalorama server for integration tests."""

    def __init__(self):
        self.online = True
        self.register_amount = 100.0
        self.synced_events = []
        self.synced_uuids = set()
        self.undo_calls = []
        self.exported_order_server_ids = set()
        self.exported_tx_server_ids = set()
        self.recent_orders = []
        self.recent_transactions = []
        self.printed_receipts = []
        self.drawer_opens = 0
        self.terminal_calls = []
        self.terminal_should_fail = False
        self.user_avatar_checksum = "chk-user-1"
        self.user_avatar_bytes = SAMPLE_PNG

        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def _send(self, code, data, ctype="application/json"):
                raw = data if isinstance(data, bytes) else json.dumps(data).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                parsed = urlparse(self.path)
                if parsed.path == "/open_drawer":
                    outer.drawer_opens += 1
                    self._send(200, {"success": True})
                    return

                if not outer.online:
                    self._send(503, {"ok": False, "error": "Simulated offline"})
                    return

                if parsed.path == "/api/v1/pos/health":
                    self._send(200, {"ok": True, "server_time": "2026-12-03T11:00:00+01:00"})
                elif parsed.path == "/api/v1/pos/registers":
                    self._send(200, {"ok": True, "registers": [{"id": 1, "name": "Empfang", "status": "active"}]})
                elif parsed.path == "/api/v1/pos/bootstrap":
                    self._send(
                        200,
                        {
                            "ok": True,
                            "server_time": "2026-12-03T11:00:00+01:00",
                            "cash_register": {
                                "id": 1,
                                "name": "Empfang",
                                "status": "active",
                                "amount": outer.register_amount,
                                "stock_location_id": 1,
                                "precreated_tabs": "Tisch 1, Tisch 2",
                                "terminal_ip": "127.0.0.1",
                                "terminal_port": 4100,
                                "printer_ip": "127.0.0.1",
                                "printer_port": outer.port,
                            },
                            "other_registers": [{"id": 2, "name": "Cafe", "status": "active"}],
                            "sections": [
                                {
                                    "id": 10,
                                    "name": "Getränke",
                                    "cash_register_id": 1,
                                    "article_sections": [
                                        {"article_id": 101, "sort_order": 2},
                                        {"article_id": 102, "sort_order": 1},
                                    ],
                                }
                            ],
                            "article_categories": [{"id": 5, "name": "Getränke"}],
                            "articles": [
                                {
                                    "id": 101,
                                    "name": "Espresso",
                                    "sku": "ESP-1",
                                    "barcode": "111111",
                                    "price": 4.50,
                                    "price_type": "fixed",
                                    "status": "active",
                                    "is_voucher": False,
                                    "article_category_id": 5,
                                    "booking_account": "3200",
                                    "tax_rate": 8.1,
                                    "picture": "",
                                    "image_path": "/mock/espresso.png",
                                    "image_checksum": "chk-esp-1",
                                },
                                {
                                    "id": 102,
                                    "name": "Tee",
                                    "sku": "TEE-1",
                                    "barcode": "222222",
                                    "price": 4.00,
                                    "price_type": "fixed",
                                    "status": "active",
                                    "is_voucher": False,
                                    "article_category_id": None,
                                    "booking_account": "3200",
                                    "tax_rate": 8.1,
                                    "picture": "",
                                    "image_path": None,
                                    "image_checksum": None,
                                },
                                {
                                    "id": 103,
                                    "name": "T-Shirt",
                                    "sku": "TSH-1",
                                    "barcode": "333333",
                                    "price": 25.00,
                                    "price_type": "fixed",
                                    "status": "active",
                                    "is_voucher": False,
                                    "article_category_id": None,
                                    "booking_account": "3200",
                                    "tax_rate": 8.1,
                                    "picture": "",
                                    "image_path": None,
                                    "image_checksum": None,
                                },
                                {
                                    "id": 104,
                                    "name": "Gutschein Frei",
                                    "sku": "GUT-FREE",
                                    "barcode": "444444",
                                    "price": 20.00,
                                    "price_type": "free",
                                    "status": "active",
                                    "is_voucher": True,
                                    "article_category_id": 5,
                                    "booking_account": "2215",
                                    "tax_rate": 0.0,
                                    "picture": "",
                                    "image_path": None,
                                    "image_checksum": None,
                                },
                                {
                                    "id": 105,
                                    "name": "Trinkgeld",
                                    "sku": "TIP-1",
                                    "barcode": "tip",
                                    "price": 0.00,
                                    "price_type": "free",
                                    "status": "active",
                                    "is_voucher": False,
                                    "article_category_id": None,
                                    "booking_account": "3299",
                                    "tax_rate": 0.0,
                                    "picture": "",
                                    "image_path": None,
                                    "image_checksum": None,
                                },
                            ],
                            "variants": [
                                {
                                    "id": 201,
                                    "article_id": 103,
                                    "name": "Size M",
                                    "sku": "TSH-1-M",
                                    "barcode": "333333-M",
                                    "price": 25.00,
                                    "picture": "",
                                    "image_path": "/mock/shirt-m.png",
                                    "image_checksum": "chk-sh-m",
                                },
                                {
                                    "id": 202,
                                    "article_id": 103,
                                    "name": "Size L",
                                    "sku": "TSH-1-L",
                                    "barcode": "333333-L",
                                    "price": 27.00,
                                    "picture": "",
                                    "image_path": None,
                                    "image_checksum": None,
                                },
                            ],
                            "users": [
                                {
                                    "id": 1,
                                    "name": "Max Muster",
                                    "pin": "1234",
                                    "role": "Admin",
                                    "image_path": "/mock/user-1.png",
                                    "image_checksum": outer.user_avatar_checksum,
                                },
                                {
                                    "id": 2,
                                    "name": "Anna Front",
                                    "pin": "9999",
                                    "role": "Front",
                                    "image_path": None,
                                    "image_checksum": None,
                                },
                            ],
                            "recent_orders": outer.recent_orders,
                            "recent_transactions": outer.recent_transactions,
                        },
                    )
                elif parsed.path in ("/mock/espresso.png", "/mock/shirt-m.png"):
                    self._send(200, SAMPLE_PNG, ctype="image/png")
                elif parsed.path == "/mock/user-1.png":
                    self._send(200, outer.user_avatar_bytes, ctype="image/png")
                else:
                    self._send(404, {"ok": False})

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}
                parsed = urlparse(self.path)

                # Printorama mock
                if parsed.path == "/print":
                    outer.printed_receipts.append(body)
                    self._send(200, {"success": True, "result_message": "Gedruckt"})
                    return

                # Terminalorama mock
                if parsed.path in ("/pay", "/abort", "/reprint"):
                    outer.terminal_calls.append((parsed.path, body))
                    if parsed.path == "/pay" and outer.terminal_should_fail:
                        self._send(
                            422,
                            {
                                "success": False,
                                "result_code": 51,
                                "overall_result": "Failure",
                                "result_message": "Karte abgelehnt",
                            },
                        )
                        return
                    self._send(200, {"success": True, "result_code": 0, "result_message": "OK"})
                    return

                if not outer.online:
                    self._send(503, {"ok": False, "error": "Simulated offline"})
                    return

                if parsed.path == "/api/v1/pos/sync":
                    results = []
                    for ev in body.get("events") or []:
                        uid = ev["client_uuid"]
                        if uid in outer.synced_uuids:
                            results.append({"client_uuid": uid, "status": "already_synced", "server_id": 900})
                            continue
                        outer.synced_uuids.add(uid)
                        outer.synced_events.append(ev)
                        et = ev["event_type"]
                        pl = ev["payload"]
                        if et == "order" and pl.get("payment_method") == "cash":
                            total = sum(float(i["net_price"]) for i in pl["items"])
                            cash_paid = max(total - float(pl.get("voucher_amount") or 0), 0.0)
                            outer.register_amount = round(outer.register_amount + cash_paid, 2)
                        elif et in ("withdrawal", "transfer"):
                            outer.register_amount = round(outer.register_amount - float(pl["amount"]), 2)
                        elif et == "cash_count":
                            outer.register_amount = round(float(pl["total_counted"]), 2)
                        elif et == "undo_order":
                            outer.undo_calls.append(("sync_undo_order", pl))
                        elif et == "undo_transaction":
                            outer.undo_calls.append(("sync_undo_transaction", pl))
                        results.append(
                            {
                                "client_uuid": uid,
                                "status": "synced",
                                "server_id": 1000 + len(outer.synced_events),
                            }
                        )
                    self._send(
                        200,
                        {
                            "ok": True,
                            "results": results,
                            "cash_register": {"id": 1, "name": "Empfang", "amount": outer.register_amount},
                        },
                    )
                    return

                if parsed.path == "/api/v1/pos/undo":
                    outer.undo_calls.append(("undo", body))
                    ttype = body.get("target_type")
                    sid = body.get("server_id")
                    if ttype == "order" and sid in outer.exported_order_server_ids:
                        self._send(
                            422,
                            {
                                "ok": False,
                                "exported_to_bexio": True,
                                "error": "Bereits nach Bexio exportiert.",
                            },
                        )
                        return
                    if ttype == "transaction" and sid in outer.exported_tx_server_ids:
                        self._send(
                            422,
                            {
                                "ok": False,
                                "exported_to_bexio": True,
                                "error": "Bereits nach Bexio exportiert.",
                            },
                        )
                        return
                    # Adjust mock register amount for matching recent orders / transactions
                    if ttype == "order":
                        for o in list(outer.recent_orders):
                            if o["id"] == sid or (body.get("client_uuid") and o.get("client_uuid") == body.get("client_uuid")):
                                if o.get("payment_method") == "cash":
                                    cash_paid = max(float(o["total_amount"]) - float(o.get("voucher_amount") or 0), 0.0)
                                    outer.register_amount = round(outer.register_amount - cash_paid, 2)
                                outer.recent_orders.remove(o)
                    elif ttype == "transaction":
                        for t in list(outer.recent_transactions):
                            if t["id"] == sid or (body.get("client_uuid") and t.get("client_uuid") == body.get("client_uuid")):
                                if t.get("transaction_type") == "removal":
                                    outer.register_amount = round(outer.register_amount + float(t["amount"]), 2)
                                outer.recent_transactions.remove(t)
                    self._send(
                        200,
                        {
                            "ok": True,
                            "status": "undone",
                            "cash_register": {"id": 1, "name": "Empfang", "amount": outer.register_amount},
                        },
                    )
                    return

                self._send(404, {"ok": False})

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def stop(self):
        self._httpd.shutdown()
        self._httpd.server_close()


class PosEndToEndTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmpdir.name)
        self.mock_srv = MockKassoramaServer()

        self.db = PosDatabase(self.tmp_path / "pos.db")
        self.images_dir = self.tmp_path / "images"
        self.config = PosConfig(
            server_url=self.mock_srv.url,
            cash_register_id=1,
            terminalorama_url=self.mock_srv.url,
            printer_ip_override="127.0.0.1",
            printer_port_override=self.mock_srv.port,
        )
        self.sync = SyncManager(db=self.db, config=self.config, images_dir=self.images_dir)
        web_dir = Path(__file__).resolve().parent.parent / "kassorama_pos" / "web"
        self.ctx = PosAppContext(
            db=self.db,
            config=self.config,
            sync=self.sync,
            images_dir=self.images_dir,
            web_dir=web_dir,
        )
        self.local_server = LocalPosServer(ctx=self.ctx, host="127.0.0.1", port=0)
        self.local_server.start()

        # Perform initial bootstrap sync including image download
        res = self.sync.sync_now(download_images_async=False)
        self.assertTrue(res["ok"])

    def tearDown(self):
        self.local_server.stop()
        self.db.close()
        self.mock_srv.stop()
        self.tmpdir.cleanup()

    def _login(self, user_id=1, pin="1234"):
        r = requests.post(f"{self.local_server.url}/api/login", json={"user_id": user_id, "pin": pin})
        self.assertEqual(r.status_code, 200)
        return r.json()

    def test_bootstrap_and_local_image_caching(self):
        self.assertTrue(self.db.has_cached_bootstrap(1))
        art = self.db.get_article(101)
        self.assertIsNotNone(art["local_image_path"])
        self.assertTrue((self.images_dir / art["local_image_path"]).exists())

        # User avatar was downloaded and cached during startup sync
        users = requests.get(f"{self.local_server.url}/api/users").json()["users"]
        max_user = [u for u in users if u["id"] == 1][0]
        anna_user = [u for u in users if u["id"] == 2][0]
        self.assertIsNotNone(max_user["display_image_url"])
        self.assertIsNone(anna_user["display_image_url"])
        self.assertTrue((self.images_dir / max_user["local_image_path"]).exists())

        # Local server serves both cached article and cached user images even when remote server is offline
        self.mock_srv.online = False
        img_resp = requests.get(f"{self.local_server.url}{art['display_image_url']}")
        self.assertEqual(img_resp.status_code, 200)
        self.assertEqual(img_resp.content, SAMPLE_PNG)

        user_img_resp = requests.get(f"{self.local_server.url}{max_user['display_image_url']}")
        self.assertEqual(user_img_resp.status_code, 200)
        self.assertEqual(user_img_resp.content, SAMPLE_PNG)

    def test_user_avatar_syncs_synchronously_on_startup_and_updates_on_checksum_change(self):
        # Even with download_images_async=True (as used during startup /api/sync),
        # user avatars must be cached before sync_now returns.
        updated_png = SAMPLE_PNG + b"v2"
        self.mock_srv.user_avatar_checksum = "chk-user-1-v2"
        self.mock_srv.user_avatar_bytes = updated_png

        res = self.sync.sync_now(download_images_async=True)
        self.assertTrue(res["ok"])

        users = requests.get(f"{self.local_server.url}/api/users").json()["users"]
        max_user = [u for u in users if u["id"] == 1][0]
        self.assertIsNotNone(max_user["display_image_url"])

        # Go offline immediately and confirm the newly updated avatar is already cached on disk
        self.mock_srv.online = False
        resp = requests.get(f"{self.local_server.url}{max_user['display_image_url']}")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.content, updated_png)

    def test_legacy_users_table_migrates_avatar_columns(self):
        import sqlite3

        legacy_path = self.tmp_path / "legacy.db"
        conn = sqlite3.connect(str(legacy_path))
        conn.execute(
            "CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT NOT NULL, pin TEXT NOT NULL, role TEXT DEFAULT '')"
        )
        conn.execute("INSERT INTO users (id, name, pin, role) VALUES (1, 'Legacy User', '1234', 'Admin')")
        conn.commit()
        conn.close()

        migrated_db = PosDatabase(legacy_path)
        try:
            users = migrated_db.list_users()
            self.assertEqual(len(users), 1)
            self.assertEqual(users[0]["name"], "Legacy User")
            self.assertIsNone(users[0]["display_image_url"])
        finally:
            migrated_db.close()

    def test_login_and_logout(self):
        bad = requests.post(f"{self.local_server.url}/api/login", json={"user_id": 1, "pin": "0000"})
        self.assertEqual(bad.status_code, 401)

        ok = self._login(1, "1234")
        self.assertEqual(ok["user"]["name"], "Max Muster")

        st = requests.get(f"{self.local_server.url}/api/status").json()
        self.assertEqual(st["current_user"]["name"], "Max Muster")

        requests.post(f"{self.local_server.url}/api/logout")
        st2 = requests.get(f"{self.local_server.url}/api/status").json()
        self.assertIsNone(st2["current_user"])

    def test_section_ordering_and_prioritized_search(self):
        self._login()
        # Section 10 ("Getränke"): Tee (sort_order 1), Espresso (sort_order 2), Gutschein Frei (matched via category "Getränke")
        arts = self.db.get_section_articles(1, 10)
        self.assertEqual([a["id"] for a in arts], [102, 101, 104])

        # Variant barcode match adds variant directly
        r = requests.post(f"{self.local_server.url}/api/pos/search-add", json={"query": "333333-M"}).json()
        self.assertEqual(r["action"], "added")
        self.assertEqual(r["order"]["items"][0]["variant_name"], "Size M")

        # Article with variants prompts variant selection
        r2 = requests.post(f"{self.local_server.url}/api/pos/search-add", json={"query": "TSH-1"}).json()
        self.assertEqual(r2["action"], "choose_variant")
        self.assertEqual(len(r2["variants"]), 2)

        # Free price article prompts free_price
        r3 = requests.post(f"{self.local_server.url}/api/pos/search-add", json={"query": "444444"}).json()
        self.assertEqual(r3["action"], "free_price")

        # Partial name matching multiple articles returns search_results
        r4 = requests.post(f"{self.local_server.url}/api/pos/search-add", json={"query": "e"}).json()
        self.assertEqual(r4["action"], "search_results")
        self.assertGreater(len(r4["articles"]), 1)

    def test_free_price_separate_lines_and_item_discount_rounding(self):
        self._login()
        # Adding same free price article twice must produce two distinct lines
        requests.post(f"{self.local_server.url}/api/pos/add-free-price", json={"article_id": 104, "price": 15.0})
        requests.post(f"{self.local_server.url}/api/pos/add-free-price", json={"article_id": 104, "price": 25.0})
        order = self.db.get_current_order(1)
        self.assertEqual(len(order["items"]), 2)

        # Apply 10% discount on 4.50 -> 4.05 (exact 0.05)
        requests.post(f"{self.local_server.url}/api/pos/add-article", json={"article_id": 101})
        order = self.db.get_current_order(1)
        esp_item = [i for i in order["items"] if i["article_id"] == 101][0]
        r = requests.post(
            f"{self.local_server.url}/api/pos/update-item-discount",
            json={"item_id": esp_item["id"], "discount_value": 7, "discount_type": "percent"},
        ).json()
        updated_esp = [i for i in r["order"]["items"] if i["id"] == esp_item["id"]][0]
        # 4.50 - 7% = 4.185 -> rounded to 0.05 = 4.20
        self.assertAlmostEqual(updated_esp["net_price"], 4.20, places=2)
        self.assertAlmostEqual(updated_esp["discount"], 0.30, places=2)

    def test_park_merge_and_restore_orders(self):
        self._login()
        requests.post(f"{self.local_server.url}/api/pos/add-article", json={"article_id": 101})
        r = requests.post(f"{self.local_server.url}/api/pos/park-order", json={"name": "Tisch 1"}).json()
        self.assertTrue(r["ok"])
        self.assertEqual(len(r["parked_orders"]), 1)
        tisch1_id = r["parked_orders"][0]["id"]

        # Add another Espresso and merge into Tisch 1
        requests.post(f"{self.local_server.url}/api/pos/add-article", json={"article_id": 101})
        r2 = requests.post(f"{self.local_server.url}/api/pos/park-order", json={"target_order_id": tisch1_id}).json()
        self.assertTrue(r2["ok"])
        self.assertEqual(r2["order"]["name"], "Tisch 1")
        self.assertEqual(r2["order"]["items"][0]["quantity"], 2)

        # Park again and verify restore guard when cart is non-empty
        requests.post(f"{self.local_server.url}/api/pos/park-order", json={"name": "Tisch 1"})
        requests.post(f"{self.local_server.url}/api/pos/add-article", json={"article_id": 102})
        blocked = requests.post(f"{self.local_server.url}/api/pos/restore-order", json={"order_id": tisch1_id})
        self.assertEqual(blocked.status_code, 422)

    def test_offline_sales_withdraw_transfer_cash_count_and_resync(self):
        self._login()

        # Simulate Kassorama server going OFFLINE
        self.mock_srv.online = False
        sync_offline = self.sync.sync_now(download_images_async=False)
        self.assertFalse(sync_offline["online"])

        # 1. Offline Cash Sale with tip, discount, and voucher
        requests.post(f"{self.local_server.url}/api/pos/add-article", json={"article_id": 101})  # 4.50
        requests.post(f"{self.local_server.url}/api/pos/add-article", json={"article_id": 101})  # 9.00
        requests.post(f"{self.local_server.url}/api/pos/add-free-price", json={"article_id": 105, "price": 1.00})  # tip -> 10.00

        pay_res = requests.post(
            f"{self.local_server.url}/api/pos/process-payment",
            json={
                "payment_method": "cash",
                "discount_value": 10,
                "discount_type": "percent",  # 10.00 - 1.00 = 9.00
                "voucher_amount": 2.00,  # to_pay = 7.00
                "voucher_code": "GUT2",
                "amount_tendered": 10.00,
            },
        )
        self.assertEqual(pay_res.status_code, 200)
        pay_data = pay_res.json()
        self.assertTrue(pay_data["success"])
        self.assertAlmostEqual(pay_data["receipt_data"]["total_amount"], 7.00, places=2)
        self.assertAlmostEqual(pay_data["receipt_data"]["change"], 3.00, places=2)
        self.assertGreaterEqual(self.mock_srv.drawer_opens, 1)

        # Print receipt locally while server is offline
        pr = requests.post(
            f"{self.local_server.url}/api/pos/print-receipt",
            json={"receipt_data": pay_data["receipt_data"]},
        )
        self.assertEqual(pr.status_code, 200)
        self.assertEqual(len(self.mock_srv.printed_receipts), 1)

        # Local balance should now be 100.0 + 7.00 = 107.00
        self.assertAlmostEqual(self.db.get_primary_register()["amount"], 107.00, places=2)

        # 2. Offline Card Sale (with decline first, then approval)
        requests.post(f"{self.local_server.url}/api/pos/add-article", json={"article_id": 102})  # 4.00
        self.mock_srv.terminal_should_fail = True
        declined = requests.post(
            f"{self.local_server.url}/api/pos/process-payment",
            json={"payment_method": "card"},
        )
        self.assertEqual(declined.status_code, 422)
        self.assertEqual(len(self.db.get_current_order(1)["items"]), 1)  # cart preserved

        self.mock_srv.terminal_should_fail = False
        approved = requests.post(
            f"{self.local_server.url}/api/pos/process-payment",
            json={"payment_method": "card"},
        )
        self.assertEqual(approved.status_code, 200)
        # Card payment must NOT change cash balance
        self.assertAlmostEqual(self.db.get_primary_register()["amount"], 107.00, places=2)

        # 3. Offline Cash Withdrawal (20 CHF) -> 87.00
        wd = requests.post(
            f"{self.local_server.url}/api/pos/withdraw-cash",
            json={"amount": 20.0, "reason": "Abschöpfen"},
        )
        self.assertEqual(wd.status_code, 200)
        self.assertAlmostEqual(self.db.get_primary_register()["amount"], 87.00, places=2)

        # 4. Offline Transfer to Cafe (15 CHF) -> 72.00
        tr = requests.post(
            f"{self.local_server.url}/api/pos/withdraw-cash",
            json={"amount": 15.0, "reason": "Transfer", "target_register_id": 2},
        )
        self.assertEqual(tr.status_code, 200)
        self.assertAlmostEqual(self.db.get_primary_register()["amount"], 72.00, places=2)

        # 5. Offline Kassensturz (counted 70.50 -> diff -1.50)
        cc = requests.post(
            f"{self.local_server.url}/api/pos/cash-count",
            json={"total_counted": 70.50},
        )
        self.assertEqual(cc.status_code, 200)
        self.assertAlmostEqual(self.db.get_primary_register()["amount"], 70.50, places=2)

        # Verify all 5 events are queued offline
        self.assertEqual(self.db.count_pending_sync_events(), 5)

        # Verify Transaktionen view shows all 5 entries with accurate running balances
        tx_resp = requests.get(f"{self.local_server.url}/api/pos/transactions").json()
        rows = tx_resp["history_by_day"][0]["rows"]
        self.assertEqual(len(rows), 5)
        self.assertAlmostEqual(rows[0]["balance"], 70.50, places=2)  # newest: Kassensturz
        self.assertAlmostEqual(rows[1]["balance"], 72.00, places=2)  # transfer to
        self.assertAlmostEqual(rows[2]["balance"], 87.00, places=2)  # withdrawal
        self.assertAlmostEqual(rows[3]["balance"], 107.00, places=2)  # card sale
        self.assertAlmostEqual(rows[4]["balance"], 107.00, places=2)  # cash sale

        # Bring server BACK ONLINE and sync
        self.mock_srv.online = True
        sync_back = self.sync.sync_now(download_images_async=False)
        self.assertTrue(sync_back["ok"])
        self.assertTrue(sync_back["online"])
        self.assertEqual(self.db.count_pending_sync_events(), 0)
        self.assertEqual(len(self.mock_srv.synced_events), 5)
        self.assertAlmostEqual(self.mock_srv.register_amount, 70.50, places=2)
        self.assertAlmostEqual(self.db.get_primary_register()["amount"], 70.50, places=2)

    def test_round_chf_05(self):
        self.assertAlmostEqual(round_chf_05(4.185), 4.20, places=2)
        self.assertAlmostEqual(round_chf_05(4.12), 4.10, places=2)
        self.assertAlmostEqual(round_chf_05(4.13), 4.15, places=2)

    def test_undo_can_delete_flags_and_online_offline_undo_flows(self):
        self._login()

        # Populate server bootstrap with exported & unexported orders/transactions
        self.mock_srv.register_amount = 109.0
        self.mock_srv.recent_orders = [
            {
                "id": 501,
                "client_uuid": "srv-ord-cash",
                "cash_register_id": 1,
                "status": "completed",
                "total_amount": 9.0,
                "discount": 0.0,
                "voucher": "",
                "voucher_code": "",
                "voucher_amount": 0.0,
                "payment_method": "cash",
                "user_name": "Max Muster",
                "exported_to_bexio": False,
                "created_at": "2026-12-08T10:00:00+01:00",
                "updated_at": "2026-12-08T10:00:00+01:00",
                "items": [
                    {
                        "article_id": 101,
                        "variant_id": None,
                        "article_name": "Espresso",
                        "variant_name": None,
                        "quantity": 2,
                        "unit_price": 4.5,
                        "gross_price": 9.0,
                        "discount": 0.0,
                        "net_price": 9.0,
                        "tax_rate": 8.1,
                        "price_type": "fixed",
                    }
                ],
            },
            {
                "id": 502,
                "client_uuid": "srv-ord-exported",
                "cash_register_id": 1,
                "status": "completed",
                "total_amount": 4.0,
                "discount": 0.0,
                "voucher": "",
                "voucher_code": "",
                "voucher_amount": 0.0,
                "payment_method": "card",
                "user_name": "Max Muster",
                "exported_to_bexio": True,
                "created_at": "2026-12-08T09:00:00+01:00",
                "updated_at": "2026-12-08T09:00:00+01:00",
                "items": [],
            },
        ]
        self.mock_srv.recent_transactions = [
            {
                "id": 601,
                "client_uuid": "srv-tx-rem",
                "cash_register_id": 1,
                "transaction_type": "removal",
                "amount": 10.0,
                "description": "Support",
                "user_name": "Max Muster",
                "exported_to_bexio": False,
                "created_at": "2026-12-08T10:05:00+01:00",
            },
            {
                "id": 602,
                "client_uuid": "srv-tx-tr-to",
                "cash_register_id": 1,
                "transaction_type": "transfer to",
                "amount": 15.0,
                "description": "Transfer nach Cafe",
                "user_name": "Max Muster",
                "exported_to_bexio": False,
                "created_at": "2026-12-08T10:06:00+01:00",
            },
            {
                "id": 603,
                "client_uuid": "srv-tx-tr-from",
                "cash_register_id": 1,
                "transaction_type": "transfer from",
                "amount": 15.0,
                "description": "Transfer von Cafe",
                "user_name": "Max Muster",
                "exported_to_bexio": False,
                "created_at": "2026-12-08T10:07:00+01:00",
            },
            {
                "id": 604,
                "client_uuid": "srv-tx-rec",
                "cash_register_id": 1,
                "transaction_type": "reconciliation",
                "amount": -0.5,
                "description": "Kassensturz",
                "user_name": "Max Muster",
                "exported_to_bexio": False,
                "created_at": "2026-12-08T10:08:00+01:00",
            },
        ]

        res = self.sync.sync_now(download_images_async=False)
        self.assertTrue(res["ok"])

        tx_resp = requests.get(f"{self.local_server.url}/api/pos/transactions").json()
        rows_by_uuid = {r["client_uuid"]: r for g in tx_resp["history_by_day"] for r in g["rows"]}

        self.assertTrue(rows_by_uuid["srv-ord-cash"]["can_delete"])
        self.assertFalse(rows_by_uuid["srv-ord-exported"]["can_delete"])
        self.assertTrue(rows_by_uuid["srv-tx-rem"]["can_delete"])
        self.assertFalse(rows_by_uuid["srv-tx-tr-to"]["can_delete"])
        self.assertFalse(rows_by_uuid["srv-tx-tr-from"]["can_delete"])
        self.assertFalse(rows_by_uuid["srv-tx-rec"]["can_delete"])

        # Online undo of synced cash order -> balance 109 - 9 = 100
        u1 = requests.post(
            f"{self.local_server.url}/api/pos/undo-transaction",
            json={"target_type": "order", "id": rows_by_uuid["srv-ord-cash"]["id"]},
        )
        self.assertEqual(u1.status_code, 200)
        self.assertAlmostEqual(self.db.get_primary_register()["amount"], 100.0, places=2)
        self.assertAlmostEqual(self.mock_srv.register_amount, 100.0, places=2)

        # If server reports removal was exported to Bexio in the meantime -> 422 and locally marked exported
        self.mock_srv.exported_tx_server_ids.add(601)
        u_blocked = requests.post(
            f"{self.local_server.url}/api/pos/undo-transaction",
            json={"target_type": "transaction", "id": rows_by_uuid["srv-tx-rem"]["id"]},
        )
        self.assertEqual(u_blocked.status_code, 422)
        self.assertTrue(u_blocked.json()["exported_to_bexio"])

        tx_resp2 = requests.get(f"{self.local_server.url}/api/pos/transactions").json()
        rows_by_uuid2 = {r["client_uuid"]: r for g in tx_resp2["history_by_day"] for r in g["rows"]}
        self.assertFalse(rows_by_uuid2["srv-tx-rem"]["can_delete"])

        # Offline creation + offline undo cancels pending sync_queue item cleanly
        self.mock_srv.online = False
        requests.post(f"{self.local_server.url}/api/pos/add-article", json={"article_id": 101})  # 4.50
        pay = requests.post(
            f"{self.local_server.url}/api/pos/process-payment",
            json={"payment_method": "cash", "amount_tendered": 5.0},
        )
        self.assertEqual(pay.status_code, 200)
        self.assertAlmostEqual(self.db.get_primary_register()["amount"], 104.50, places=2)
        self.assertEqual(self.db.count_pending_sync_events(), 1)

        local_order_id = pay.json()["order_id"]
        u_off = requests.post(
            f"{self.local_server.url}/api/pos/undo-transaction",
            json={"target_type": "order", "id": local_order_id},
        )
        self.assertEqual(u_off.status_code, 200)
        self.assertAlmostEqual(self.db.get_primary_register()["amount"], 100.0, places=2)
        self.assertEqual(self.db.count_pending_sync_events(), 0)

        # Offline withdrawal + offline undo adds cash back and cancels queue item
        wd = requests.post(
            f"{self.local_server.url}/api/pos/withdraw-cash",
            json={"amount": 20.0, "reason": "Offline Removal"},
        )
        self.assertEqual(wd.status_code, 200)
        self.assertAlmostEqual(self.db.get_primary_register()["amount"], 80.0, places=2)
        self.assertEqual(self.db.count_pending_sync_events(), 1)

        tx_resp3 = requests.get(f"{self.local_server.url}/api/pos/transactions").json()
        offline_wd_row = [r for g in tx_resp3["history_by_day"] for r in g["rows"] if r["details"] == "Offline Removal"][0]
        self.assertTrue(offline_wd_row["can_delete"])

        u_wd = requests.post(
            f"{self.local_server.url}/api/pos/undo-transaction",
            json={"target_type": "transaction", "id": offline_wd_row["id"]},
        )
        self.assertEqual(u_wd.status_code, 200)
        self.assertAlmostEqual(self.db.get_primary_register()["amount"], 100.0, places=2)
        self.assertEqual(self.db.count_pending_sync_events(), 0)

    def test_enter_guard_and_variant_modal_images(self):
        self.sync.sync_now(download_images_async=False)
        self._login()

        # Verify static frontend assets enforce Enter only for search boxes & larger variant images
        index_html = requests.get(f"{self.local_server.url}/").text
        app_js = requests.get(f"{self.local_server.url}/static/app.js").text
        styles_css = requests.get(f"{self.local_server.url}/static/styles.css").text

        self.assertIn('id="pos-search-form" class="search-bar-card" data-allow-enter-submit="true"', index_html)
        self.assertIn('id="pos-search-input" class="input" type="text" data-allow-enter-submit="true"', index_html)
        self.assertIn('id="pin-input" type="password" class="pin-input" data-allow-enter-submit="true"', index_html)

        # Ensure PIN and POS search allow Enter, while non-search modals do not auto-submit
        self.assertIn("submitPin();", app_js)
        self.assertIn("handleSearchSubmit(e);", app_js)
        self.assertNotIn("if (e.key === 'Enter') submitItemDiscount()", app_js)
        self.assertNotIn("if (e.key === 'Enter') submitFreePrice()", app_js)
        self.assertNotIn("if (e.key === 'Enter') $('park-confirm-btn').click()", app_js)
        self.assertIn("allowEnterSubmit", app_js)

        # Variant modal shows only the variant's own image (no fallback to parent article image)
        self.assertNotIn("fallbackImageUrl", app_js)
        self.assertIn("v.display_image_url", app_js)
        self.assertIn('class="variant-img-box"', app_js)
        self.assertIn(".variant-img-box {", styles_css)

        # Verify API returns article display_image_url alongside variants for choose_variant
        r = requests.post(f"{self.local_server.url}/api/pos/add-article", json={"article_id": 103})
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["action"], "choose_variant")
        self.assertTrue(len(body["variants"]) >= 2)
        self.assertIn("display_image_url", body["article"])
        self.assertTrue(body["variants"][0]["display_image_url"].startswith("/images/variant_201_"))

    def test_withdrawal_and_cash_count_slip_printing(self):
        self.sync.sync_now(download_images_async=False)
        self._login()

        # 1. Bargeld Entnahme returns slip receipt_data with amount, reason, user, register, timestamp
        wd_res = requests.post(
            f"{self.local_server.url}/api/pos/withdraw-cash",
            json={"amount": 25.50, "reason": "Abschöpfen"},
        )
        self.assertEqual(wd_res.status_code, 200)
        wd_body = wd_res.json()
        wd_slip = wd_body.get("receipt_data")
        self.assertIsNotNone(wd_slip)
        self.assertEqual(wd_slip["type"], "withdrawal")
        self.assertEqual(wd_slip["title"], "BARGELD ENTNAHME")
        self.assertEqual(wd_slip["cash_register"], "Empfang")
        self.assertEqual(wd_slip["user"], "Max Muster")
        self.assertAlmostEqual(wd_slip["amount"], 25.50, places=2)
        self.assertEqual(wd_slip["reason"], "Abschöpfen")
        self.assertRegex(wd_slip["timestamp"], r"^\d{2}\.\d{2}\.\d{4} \d{2}:\d{2}$")

        # Printing the withdrawal slip forwards it to Printorama
        pr_wd = requests.post(
            f"{self.local_server.url}/api/pos/print-receipt",
            json={"receipt_data": wd_slip},
        )
        self.assertEqual(pr_wd.status_code, 200)
        self.assertEqual(self.mock_srv.printed_receipts[-1]["type"], "withdrawal")
        self.assertEqual(self.mock_srv.printed_receipts[-1]["reason"], "Abschöpfen")

        # 2. Kassensturz with NO difference does NOT return slip receipt_data
        # Register balance is now 100.00 - 25.50 = 74.50
        cc_exact = requests.post(
            f"{self.local_server.url}/api/pos/cash-count",
            json={"total_counted": 74.50},
        )
        self.assertEqual(cc_exact.status_code, 200)
        cc_exact_body = cc_exact.json()
        self.assertFalse(cc_exact_body["has_difference"])
        self.assertIsNone(cc_exact_body["receipt_data"])

        # 3. Kassensturz WITH a difference returns slip receipt_data
        cc_diff = requests.post(
            f"{self.local_server.url}/api/pos/cash-count",
            json={"total_counted": 70.00},
        )
        self.assertEqual(cc_diff.status_code, 200)
        cc_diff_body = cc_diff.json()
        self.assertTrue(cc_diff_body["has_difference"])
        cc_slip = cc_diff_body["receipt_data"]
        self.assertIsNotNone(cc_slip)
        self.assertEqual(cc_slip["type"], "cash_count")
        self.assertEqual(cc_slip["title"], "KASSENSTURZ DIFFERENZ")
        self.assertEqual(cc_slip["cash_register"], "Empfang")
        self.assertEqual(cc_slip["user"], "Max Muster")
        self.assertAlmostEqual(cc_slip["expected_amount"], 74.50, places=2)
        self.assertAlmostEqual(cc_slip["counted_amount"], 70.00, places=2)
        self.assertAlmostEqual(cc_slip["difference"], -4.50, places=2)
        self.assertIn("Fehlbetrag", cc_slip["reason"])

        # Printing the Kassensturz difference slip via transaction_id (reprint from Transaktionen)
        pr_cc = requests.post(
            f"{self.local_server.url}/api/pos/print-receipt",
            json={
                "transaction_id": cc_diff_body["transaction_id"],
                "balance_after": 70.00,
            },
        )
        self.assertEqual(pr_cc.status_code, 200)
        printed_cc = self.mock_srv.printed_receipts[-1]
        self.assertEqual(printed_cc["type"], "cash_count")
        self.assertAlmostEqual(printed_cc["expected_amount"], 74.50, places=2)
        self.assertAlmostEqual(printed_cc["counted_amount"], 70.00, places=2)
        self.assertAlmostEqual(printed_cc["difference"], -4.50, places=2)

        # Verify UI assets wire withdrawal and cash_count to openPrintReceiptModal
        app_js = requests.get(f"{self.local_server.url}/static/app.js").text
        self.assertIn("Entnahmebeleg drucken", app_js)
        self.assertIn("Differenzbeleg drucken", app_js)
        self.assertIn("if (res.data.has_difference && res.data.receipt_data)", app_js)
        self.assertIn("tx-reprint-slip-btn", app_js)

    def test_parked_orders_delete_and_print_as_rechnung(self):
        self.sync.sync_now(download_images_async=False)
        self._login()

        # Add 2 Espressos (9.00 CHF) and park as Tisch 1
        requests.post(f"{self.local_server.url}/api/pos/add-article", json={"article_id": 101})
        requests.post(f"{self.local_server.url}/api/pos/add-article", json={"article_id": 101})
        park = requests.post(f"{self.local_server.url}/api/pos/park-order", json={"name": "Tisch 1"})
        self.assertEqual(park.status_code, 200)
        parked_list = park.json()["parked_orders"]
        self.assertEqual(len(parked_list), 1)
        parked_id = parked_list[0]["id"]

        # Print parked order as Rechnung
        pr = requests.post(
            f"{self.local_server.url}/api/pos/print-receipt",
            json={"order_id": parked_id, "payment_method": "rechnung"},
        )
        self.assertEqual(pr.status_code, 200)
        printed = self.mock_srv.printed_receipts[-1]
        self.assertEqual(printed["payment_method"], "rechnung")
        self.assertEqual(printed["order_name"], "Tisch 1")
        self.assertEqual(printed["cashier"], "Max Muster")
        self.assertAlmostEqual(printed["total_amount"], 9.00, places=2)
        self.assertEqual(len(printed["items"]), 1)
        self.assertEqual(printed["items"][0]["quantity"], 2)

        # Even without explicit payment_method, printing a parked order defaults to rechnung
        pr_default = requests.post(
            f"{self.local_server.url}/api/pos/print-receipt",
            json={"order_id": parked_id},
        )
        self.assertEqual(pr_default.status_code, 200)
        self.assertEqual(self.mock_srv.printed_receipts[-1]["payment_method"], "rechnung")

        # Delete parked order removes it cleanly
        dl = requests.post(
            f"{self.local_server.url}/api/pos/delete-parked-order",
            json={"order_id": parked_id},
        )
        self.assertEqual(dl.status_code, 200)
        self.assertEqual(dl.json()["parked_orders"], [])
        self.assertEqual(self.db.list_parked_orders(1), [])

        # Verify frontend modal assets wire delete (left trash icon) and print (rechnung)
        index_html = requests.get(f"{self.local_server.url}/").text
        app_js = requests.get(f"{self.local_server.url}/static/app.js").text
        self.assertIn('id="modal-confirm-delete-parked"', index_html)
        self.assertIn("restore-delete-btn", app_js)
        self.assertIn("restore-print-btn", app_js)
        self.assertIn("/api/pos/delete-parked-order", app_js)
        self.assertIn("payment_method: 'rechnung'", app_js)

    def test_card_transaction_delete_warning_and_inline_qty_edit(self):
        self.sync.sync_now(download_images_async=False)
        self._login()

        # 1. Verify credit card delete popup warning text and buttons in standalone UI
        index_html = requests.get(f"{self.local_server.url}/").content.decode("utf-8")
        app_js = requests.get(f"{self.local_server.url}/static/app.js").content.decode("utf-8")
        styles_css = requests.get(f"{self.local_server.url}/static/styles.css").content.decode("utf-8")

        expected_warning = (
            "Die Kreditkarten Zahlung wird durch das Löschen der Buchung NICHT rückgängig gemacht. "
            "Wenn diese rückgängig gemacht werden soll, bitte die Geschäftsleitung informieren."
        )
        self.assertIn(expected_warning, index_html)
        self.assertIn(expected_warning, app_js)
        self.assertIn('id="undo-card-warning"', index_html)
        self.assertIn("Abbrechen", index_html)
        self.assertIn("Transaktion löschen", app_js)
        self.assertIn('data-payment-method="', app_js)
        self.assertIn("String(paymentMethod || '').toLowerCase() === 'card'", app_js)

        # 2. Verify inline quantity edit UI wiring
        self.assertIn("data-qty-edit-id=", app_js)
        self.assertIn("function startInlineQtyEdit(span)", app_js)
        self.assertIn("qty-inline-input", app_js)
        self.assertIn(".qty-inline-input {", styles_css)

        # 3. Verify backend exact quantity update via /api/pos/update-item-qty
        r_add = requests.post(f"{self.local_server.url}/api/pos/add-article", json={"article_id": 101})
        self.assertEqual(r_add.status_code, 200)
        item = r_add.json()["order"]["items"][0]
        item_id = item["id"]
        self.assertEqual(item["quantity"], 1)

        # Set exact quantity to 6
        r_set = requests.post(
            f"{self.local_server.url}/api/pos/update-item-qty",
            json={"item_id": item_id, "quantity": 6},
        )
        self.assertEqual(r_set.status_code, 200)
        updated_item = r_set.json()["order"]["items"][0]
        self.assertEqual(updated_item["quantity"], 6)
        self.assertAlmostEqual(updated_item["gross_price"], 27.0, places=2)
        self.assertAlmostEqual(updated_item["net_price"], 27.0, places=2)

        # Invalid quantity returns 422 and preserves existing quantity
        r_bad = requests.post(
            f"{self.local_server.url}/api/pos/update-item-qty",
            json={"item_id": item_id, "quantity": "-2"},
        )
        self.assertEqual(r_bad.status_code, 422)
        self.assertEqual(self.db.get_current_order(1)["items"][0]["quantity"], 6)

        # Setting quantity to 0 removes the item
        r_zero = requests.post(
            f"{self.local_server.url}/api/pos/update-item-qty",
            json={"item_id": item_id, "quantity": 0},
        )
        self.assertEqual(r_zero.status_code, 200)
        self.assertEqual(r_zero.json()["order"]["items"], [])

        # Free-price item stays capped at quantity 1
        r_free = requests.post(
            f"{self.local_server.url}/api/pos/add-free-price",
            json={"article_id": 104, "price": 15.0},
        )
        self.assertEqual(r_free.status_code, 200)
        free_item_id = r_free.json()["order"]["items"][0]["id"]
        r_free_qty = requests.post(
            f"{self.local_server.url}/api/pos/update-item-qty",
            json={"item_id": free_item_id, "quantity": 4},
        )
        self.assertEqual(r_free_qty.status_code, 200)
        self.assertEqual(r_free_qty.json()["order"]["items"][0]["quantity"], 1)


if __name__ == "__main__":
    unittest.main()

