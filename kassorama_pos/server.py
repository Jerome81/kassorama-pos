"""Local HTTP/JSON backend server for the Kassorama POS WebKit2GTK UI."""

from __future__ import annotations

import json
import logging
import mimetypes
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, Optional
from urllib.parse import parse_qs, unquote, urlparse

from .config import PosConfig
from .db import PosDatabase
from .hardware import HardwareError, PrintoramaClient, TerminaloramaClient
from .sync import SyncManager

logger = logging.getLogger(__name__)


class PosAppContext:
    def __init__(
        self,
        db: PosDatabase,
        config: PosConfig,
        sync: SyncManager,
        images_dir: Path,
        web_dir: Path,
        on_toggle_fullscreen: Optional[Callable[[], None]] = None,
    ):
        self.db = db
        self.config = config
        self.sync = sync
        self.images_dir = Path(images_dir)
        self.web_dir = Path(web_dir)
        self.on_toggle_fullscreen = on_toggle_fullscreen
        self._session_lock = threading.RLock()
        self.current_user: Optional[Dict[str, Any]] = None

    def get_user(self) -> Optional[Dict[str, Any]]:
        with self._session_lock:
            return dict(self.current_user) if self.current_user else None

    def set_user(self, user: Optional[Dict[str, Any]]) -> None:
        with self._session_lock:
            self.current_user = dict(user) if user else None

    def resolve_printer(self, reg: Optional[Dict[str, Any]]) -> tuple[str, int]:
        ip = self.config.printer_ip_override or (reg.get("printer_ip") if reg else "") or ""
        port = self.config.printer_port_override or (reg.get("printer_port") if reg else None) or 8081
        return str(ip).strip(), int(port)

    def resolve_terminal(self, reg: Optional[Dict[str, Any]]) -> tuple[str, int]:
        ip = self.config.terminal_ip_override or (reg.get("terminal_ip") if reg else "") or ""
        port = self.config.terminal_port_override or (reg.get("terminal_port") if reg else None) or 4100
        return str(ip).strip(), int(port)


def make_handler(ctx: PosAppContext):
    class PosRequestHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            logger.debug("HTTP %s - %s", self.address_string(), format % args)

        def _send_json(self, payload: Dict[str, Any], status: int = 200) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _send_file(self, path: Path, cache_control: str = "no-cache") -> None:
            if not path.exists() or not path.is_file():
                self.send_error(HTTPStatus.NOT_FOUND, "Not found")
                return
            ctype, _ = mimetypes.guess_type(str(path))
            data = path.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", ctype or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", cache_control)
            self.end_headers()
            self.wfile.write(data)

        def _read_json(self) -> Dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                return {}
            raw = self.rfile.read(length)
            try:
                return json.loads(raw.decode("utf-8"))
            except ValueError:
                return {}

        def _require_register(self) -> Dict[str, Any]:
            reg = ctx.db.get_primary_register()
            if not reg:
                raise ValueError("Keine Kasse konfiguriert oder heruntergeladen.")
            return reg

        def _require_user(self) -> Dict[str, Any]:
            user = ctx.get_user()
            if not user:
                raise PermissionError("Nicht angemeldet.")
            return user

        def _status_payload(self) -> Dict[str, Any]:
            reg = ctx.db.get_primary_register()
            sync_stat = ctx.sync.get_status()
            printer_ip, printer_port = ctx.resolve_printer(reg)
            terminal_ip, terminal_port = ctx.resolve_terminal(reg)
            if reg:
                reg = {
                    **reg,
                    "effective_printer_ip": printer_ip,
                    "effective_printer_port": printer_port,
                    "effective_terminal_ip": terminal_ip,
                    "effective_terminal_port": terminal_port,
                }
            return {
                "configured": bool(ctx.config.cash_register_id),
                "has_cached_data": ctx.db.has_cached_bootstrap(ctx.config.cash_register_id),
                "current_user": ctx.get_user(),
                "cash_register": reg,
                "config": ctx.config.to_dict(),
                **sync_stat,
            }

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            try:
                if path == "/" or path == "/index.html":
                    self._send_file(ctx.web_dir / "index.html")
                    return

                if path.startswith("/static/"):
                    rel = unquote(path[len("/static/"):]).lstrip("/")
                    target = (ctx.web_dir / rel).resolve()
                    if not str(target).startswith(str(ctx.web_dir.resolve())):
                        self.send_error(HTTPStatus.FORBIDDEN)
                        return
                    self._send_file(target)
                    return

                if path.startswith("/images/"):
                    rel = unquote(path[len("/images/"):]).lstrip("/")
                    target = (ctx.images_dir / rel).resolve()
                    if not str(target).startswith(str(ctx.images_dir.resolve())):
                        self.send_error(HTTPStatus.FORBIDDEN)
                        return
                    self._send_file(target, cache_control="public, max-age=86400")
                    return

                if path == "/api/status":
                    self._send_json(self._status_payload())
                    return

                if path == "/api/users":
                    users = ctx.db.list_users()
                    for u in users:
                        local_rel = u.get("local_image_path")
                        if local_rel and not (ctx.images_dir / local_rel).exists():
                            u["display_image_url"] = None
                    self._send_json({"ok": True, "users": users})
                    return

                if path == "/api/pos/state":
                    self._require_user()
                    reg = self._require_register()
                    reg_id = int(reg["id"])
                    sections = ctx.db.list_sections(reg_id)
                    raw_sec_id = (qs.get("section_id") or [None])[0]
                    search_query = ((qs.get("search_query") or [""])[0] or "").strip()

                    active_section_id: Optional[int] = None
                    if raw_sec_id:
                        try:
                            candidate = int(raw_sec_id)
                            if any(s["id"] == candidate for s in sections):
                                active_section_id = candidate
                        except ValueError:
                            pass
                    if active_section_id is None and sections:
                        active_section_id = sections[0]["id"]

                    if search_query:
                        search_res = ctx.db.search_articles(search_query)
                        if search_res["match_type"] == "multiple":
                            articles = search_res["articles"]
                        elif search_res["match_type"] in {"single_article", "choose_variant", "free_price"}:
                            articles = [search_res["article"]]
                        elif search_res["match_type"] == "variant":
                            art = ctx.db.get_article(search_res["variant"]["article_id"])
                            articles = [art] if art else []
                        else:
                            articles = []
                    else:
                        articles = ctx.db.get_section_articles(reg_id, active_section_id)

                    printer_ip, printer_port = ctx.resolve_printer(reg)
                    terminal_ip, terminal_port = ctx.resolve_terminal(reg)
                    reg_payload = {
                        **reg,
                        "effective_printer_ip": printer_ip,
                        "effective_printer_port": printer_port,
                        "effective_terminal_ip": terminal_ip,
                        "effective_terminal_port": terminal_port,
                    }

                    self._send_json(
                        {
                            "ok": True,
                            "cash_register": reg_payload,
                            "other_registers": ctx.db.get_other_registers(reg_id),
                            "sections": sections,
                            "active_section_id": active_section_id,
                            "search_query": search_query,
                            "articles": articles,
                            "order": ctx.db.get_current_order(reg_id),
                            "parked_orders": ctx.db.list_parked_orders(reg_id),
                            "tip_article": ctx.db.get_tip_article(),
                            "status": self._status_payload(),
                        }
                    )
                    return

                if path == "/api/pos/transactions":
                    self._require_user()
                    reg = self._require_register()
                    history = ctx.db.get_transactions_history(int(reg["id"]))
                    self._send_json(
                        {
                            "ok": True,
                            "cash_register": reg,
                            "history_by_day": history,
                            "status": self._status_payload(),
                        }
                    )
                    return

                self._send_json({"ok": False, "error": "Not found"}, status=404)
            except PermissionError as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=401)
            except ValueError as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=422)
            except Exception as exc:
                logger.exception("GET %s failed", path)
                self._send_json({"ok": False, "error": str(exc)}, status=500)

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            body = self._read_json()

            try:
                if path == "/api/remote-registers":
                    srv_url = str(body.get("server_url") or ctx.config.server_url).strip()
                    tok = str(body.get("api_token") if "api_token" in body else ctx.config.api_token)
                    regs = ctx.sync.fetch_remote_registers(server_url=srv_url, api_token=tok)
                    self._send_json({"ok": True, "registers": regs})
                    return

                if path == "/api/config":
                    if "server_url" in body:
                        ctx.config.server_url = str(body["server_url"] or "").strip().rstrip("/")
                    if "api_token" in body:
                        ctx.config.api_token = str(body["api_token"] or "").strip()
                    if "cash_register_id" in body and body["cash_register_id"] not in (None, ""):
                        ctx.config.cash_register_id = int(body["cash_register_id"])
                    if "terminalorama_url" in body:
                        ctx.config.terminalorama_url = str(body["terminalorama_url"] or "http://127.0.0.1:8080").strip().rstrip("/")
                    if "printer_ip_override" in body:
                        ctx.config.printer_ip_override = str(body["printer_ip_override"] or "").strip()
                    if "printer_port_override" in body:
                        v = body["printer_port_override"]
                        ctx.config.printer_port_override = int(v) if v not in (None, "") else None
                    if "terminal_ip_override" in body:
                        ctx.config.terminal_ip_override = str(body["terminal_ip_override"] or "").strip()
                    if "terminal_port_override" in body:
                        v = body["terminal_port_override"]
                        ctx.config.terminal_port_override = int(v) if v not in (None, "") else None
                    if "fullscreen" in body:
                        ctx.config.fullscreen = bool(body["fullscreen"])
                    ctx.config.save()

                    sync_res = ctx.sync.sync_now(download_images_async=True)
                    self._send_json(
                        {
                            "ok": True,
                            "sync": sync_res,
                            "status": self._status_payload(),
                        }
                    )
                    return

                if path == "/api/sync":
                    sync_res = ctx.sync.sync_now(download_images_async=True)
                    self._send_json({"ok": True, "sync": sync_res, "status": self._status_payload()})
                    return

                if path == "/api/window/toggle-fullscreen":
                    if ctx.on_toggle_fullscreen:
                        ctx.on_toggle_fullscreen()
                    self._send_json({"ok": True})
                    return

                if path == "/api/login":
                    user_id = int(body.get("user_id") or 0)
                    pin = str(body.get("pin") or "")
                    user = ctx.db.verify_pin(user_id, pin)
                    if not user:
                        self._send_json({"ok": False, "error": "Falscher PIN oder Benutzer."}, status=401)
                        return
                    ctx.set_user(user)
                    self._send_json({"ok": True, "user": user, "message": f"Willkommen, {user['name']}!"})
                    return

                if path == "/api/logout":
                    ctx.set_user(None)
                    self._send_json({"ok": True, "message": "Abgemeldet."})
                    return

                # --- Authenticated POS actions ---
                user = self._require_user()
                reg = self._require_register()
                reg_id = int(reg["id"])

                if path == "/api/pos/search-add":
                    query = str(body.get("query") or "").strip()
                    res = ctx.db.search_articles(query)
                    mtype = res["match_type"]
                    if mtype == "variant":
                        order, msg = ctx.db.add_variant_item(reg_id, int(res["variant"]["id"]))
                        self._send_json({"ok": True, "action": "added", "message": msg, "order": order})
                    elif mtype == "single_article":
                        order, msg = ctx.db.add_article_item(reg_id, int(res["article"]["id"]))
                        self._send_json({"ok": True, "action": "added", "message": msg, "order": order})
                    elif mtype == "choose_variant":
                        self._send_json(
                            {
                                "ok": True,
                                "action": "choose_variant",
                                "article": res["article"],
                                "variants": res["variants"],
                            }
                        )
                    elif mtype == "free_price":
                        self._send_json({"ok": True, "action": "free_price", "article": res["article"]})
                    elif mtype == "multiple":
                        self._send_json(
                            {
                                "ok": True,
                                "action": "search_results",
                                "query": query,
                                "articles": res["articles"],
                                "message": f"{len(res['articles'])} Ergebnisse für '{query}' gefunden",
                            }
                        )
                    else:
                        self._send_json(
                            {"ok": False, "action": "not_found", "error": "Artikel nicht gefunden"},
                            status=404,
                        )
                    return

                if path == "/api/pos/add-article":
                    article_id = int(body.get("article_id") or 0)
                    art = ctx.db.get_article(article_id)
                    if not art:
                        self._send_json({"ok": False, "error": "Artikel nicht gefunden"}, status=404)
                        return
                    variants = ctx.db.get_article_variants(article_id)
                    if variants:
                        self._send_json(
                            {"ok": True, "action": "choose_variant", "article": art, "variants": variants}
                        )
                        return
                    if art["price_type"] == "free":
                        self._send_json({"ok": True, "action": "free_price", "article": art})
                        return
                    order, msg = ctx.db.add_article_item(reg_id, article_id)
                    self._send_json({"ok": True, "action": "added", "message": msg, "order": order})
                    return

                if path == "/api/pos/add-variant":
                    variant_id = int(body.get("variant_id") or 0)
                    order, msg = ctx.db.add_variant_item(reg_id, variant_id)
                    self._send_json({"ok": True, "action": "added", "message": msg, "order": order})
                    return

                if path == "/api/pos/add-free-price":
                    article_id = int(body.get("article_id") or 0)
                    price = float(str(body.get("price") or 0).replace(",", "."))
                    order, msg = ctx.db.add_free_price_item(reg_id, article_id, price)
                    self._send_json({"ok": True, "action": "added", "message": msg, "order": order})
                    return

                if path == "/api/pos/update-item-qty":
                    item_id = int(body.get("item_id") or 0)
                    if "quantity" in body and body.get("quantity") is not None:
                        raw_qty = str(body.get("quantity")).strip()
                        if not raw_qty.isdigit():
                            raise ValueError("Ungültige Menge")
                        order = ctx.db.update_item_quantity(reg_id, item_id, quantity=int(raw_qty))
                    else:
                        change = int(body.get("change") or 0)
                        order = ctx.db.update_item_quantity(reg_id, item_id, change=change)
                    self._send_json({"ok": True, "order": order})
                    return

                if path == "/api/pos/remove-item":
                    item_id = int(body.get("item_id") or 0)
                    order, msg = ctx.db.remove_item(reg_id, item_id)
                    self._send_json({"ok": True, "message": msg, "order": order})
                    return

                if path == "/api/pos/update-item-discount":
                    item_id = int(body.get("item_id") or 0)
                    val = float(str(body.get("discount_value") or 0).replace(",", "."))
                    dtype = str(body.get("discount_type") or "fixed")
                    order, msg = ctx.db.update_item_discount(reg_id, item_id, val, dtype)
                    self._send_json({"ok": True, "message": msg, "order": order})
                    return

                if path == "/api/pos/park-order":
                    name = body.get("name")
                    target_id = body.get("target_order_id")
                    target_int = int(target_id) if target_id not in (None, "") else None
                    order, msg = ctx.db.park_order(reg_id, name=name, target_order_id=target_int)
                    self._send_json(
                        {
                            "ok": True,
                            "message": msg,
                            "order": order,
                            "parked_orders": ctx.db.list_parked_orders(reg_id),
                        }
                    )
                    return

                if path == "/api/pos/restore-order":
                    order_id = int(body.get("order_id") or 0)
                    order, msg = ctx.db.restore_order(reg_id, order_id)
                    self._send_json(
                        {
                            "ok": True,
                            "message": msg,
                            "order": order,
                            "parked_orders": ctx.db.list_parked_orders(reg_id),
                        }
                    )
                    return

                if path == "/api/pos/delete-parked-order":
                    order_id = int(body.get("order_id") or 0)
                    msg = ctx.db.delete_parked_order(reg_id, order_id)
                    self._send_json(
                        {
                            "ok": True,
                            "message": msg,
                            "order": ctx.db.get_current_order(reg_id),
                            "parked_orders": ctx.db.list_parked_orders(reg_id),
                        }
                    )
                    return

                if path == "/api/pos/process-payment":
                    payment_method = str(body.get("payment_method") or "cash")
                    disc_val = float(str(body.get("discount_value") or 0).replace(",", "."))
                    disc_type = str(body.get("discount_type") or "fixed")
                    voucher_amt = float(str(body.get("voucher_amount") or 0).replace(",", "."))
                    voucher_code = str(body.get("voucher_code") or "")
                    amount_tendered = body.get("amount_tendered")

                    preview = ctx.db.compute_checkout_preview(
                        reg_id,
                        discount_value=disc_val,
                        discount_type=disc_type,
                        voucher_amount=voucher_amt,
                    )

                    terminal_ip, terminal_port = ctx.resolve_terminal(reg)
                    if payment_method == "card" and terminal_ip and preview["to_pay"] > 0:
                        try:
                            TerminaloramaClient.pay(
                                base_url=ctx.config.terminalorama_url,
                                ip=terminal_ip,
                                port=terminal_port,
                                amount=preview["to_pay"],
                                currency="CHF",
                                reference_number=f"POS-{preview['order_id']}",
                            )
                        except HardwareError as exc:
                            self._send_json(
                                {
                                    "ok": False,
                                    "success": False,
                                    "result_code": exc.result_code,
                                    "overall_result": exc.overall_result,
                                    "result_message": str(exc),
                                },
                                status=422,
                            )
                            return

                    result = ctx.db.complete_payment(
                        reg_id,
                        user_name=user["name"],
                        payment_method=payment_method,
                        discount_value=disc_val,
                        discount_type=disc_type,
                        voucher_amount=voucher_amt,
                        voucher_code=voucher_code,
                        amount_tendered=amount_tendered,
                    )

                    if payment_method == "cash":
                        printer_ip, printer_port = ctx.resolve_printer(reg)
                        PrintoramaClient.try_open_drawer(ip=printer_ip, port=printer_port)

                    ctx.sync.trigger_async_push()

                    self._send_json(
                        {
                            "ok": True,
                            "success": True,
                            "result_code": 0,
                            "result_message": result["result_message"],
                            "receipt_data": result["receipt_data"],
                            "order_id": result["order_id"],
                            "status": self._status_payload(),
                        }
                    )
                    return

                if path == "/api/pos/abort-payment":
                    terminal_ip, terminal_port = ctx.resolve_terminal(reg)
                    if not terminal_ip:
                        self._send_json(
                            {
                                "ok": False,
                                "success": False,
                                "result_message": "Kein Kartenterminal für diese Kasse konfiguriert.",
                            },
                            status=422,
                        )
                        return
                    try:
                        res = TerminaloramaClient.abort(
                            base_url=ctx.config.terminalorama_url,
                            ip=terminal_ip,
                            port=terminal_port,
                        )
                        self._send_json(
                            {
                                "ok": True,
                                "success": True,
                                "result_message": res.get("result_message") or "Abbruchbefehl vom Terminal bestätigt",
                            }
                        )
                    except HardwareError as exc:
                        self._send_json(
                            {"ok": False, "success": False, "result_message": str(exc)},
                            status=422,
                        )
                    return

                if path == "/api/pos/reprint-terminal":
                    terminal_ip, terminal_port = ctx.resolve_terminal(reg)
                    if not terminal_ip:
                        self._send_json(
                            {
                                "ok": False,
                                "success": False,
                                "result_message": "Kein Kartenterminal für diese Kasse konfiguriert.",
                            },
                            status=422,
                        )
                        return
                    try:
                        TerminaloramaClient.reprint(
                            base_url=ctx.config.terminalorama_url,
                            ip=terminal_ip,
                            port=terminal_port,
                        )
                        self._send_json(
                            {
                                "ok": True,
                                "success": True,
                                "result_message": "Beleg-Nachdruck vom Terminal bestätigt. Terminal ist wieder bereit.",
                            }
                        )
                    except HardwareError as exc:
                        self._send_json(
                            {"ok": False, "success": False, "result_message": str(exc)},
                            status=422,
                        )
                    return

                if path == "/api/pos/print-receipt":
                    printer_ip, printer_port = ctx.resolve_printer(reg)
                    if not printer_ip:
                        self._send_json(
                            {
                                "ok": False,
                                "success": False,
                                "result_message": "Kein Quittungsdrucker für diese Kasse konfiguriert.",
                            },
                            status=422,
                        )
                        return
                    receipt_data = body.get("receipt_data")
                    if not receipt_data and body.get("order_id"):
                        pm_override = str(body.get("payment_method") or "").strip() or None
                        receipt_data = ctx.db.build_receipt_data_for_order(
                            int(body["order_id"]),
                            payment_method_override=pm_override,
                            fallback_cashier=user["name"],
                        )
                    elif not receipt_data and body.get("transaction_id"):
                        bal_raw = body.get("balance_after")
                        bal_val = float(bal_raw) if bal_raw not in (None, "") else None
                        receipt_data = ctx.db.build_slip_data_for_transaction(
                            int(body["transaction_id"]),
                            balance_after=bal_val,
                        )
                    if not isinstance(receipt_data, dict):
                        receipt_data = {}
                    try:
                        res = PrintoramaClient.print_receipt(
                            ip=printer_ip,
                            port=printer_port,
                            receipt_data=receipt_data,
                        )
                        self._send_json(
                            {
                                "ok": True,
                                "success": True,
                                "result_message": res.get("result_message") or "Quittung erfolgreich gedruckt",
                            }
                        )
                    except HardwareError as exc:
                        self._send_json(
                            {"ok": False, "success": False, "result_message": str(exc)},
                            status=422,
                        )
                    return

                if path == "/api/pos/open-drawer":
                    printer_ip, printer_port = ctx.resolve_printer(reg)
                    PrintoramaClient.try_open_drawer(ip=printer_ip, port=printer_port)
                    self._send_json({"ok": True})
                    return

                if path == "/api/pos/withdraw-cash":
                    amount = float(str(body.get("amount") or 0).replace(",", "."))
                    reason = str(body.get("reason") or "")
                    target_raw = body.get("target_register_id")
                    target_id = int(target_raw) if target_raw not in (None, "") else None
                    res = ctx.db.record_withdrawal(
                        reg_id,
                        user_name=user["name"],
                        amount=amount,
                        reason=reason,
                        target_register_id=target_id,
                    )
                    printer_ip, printer_port = ctx.resolve_printer(reg)
                    PrintoramaClient.try_open_drawer(ip=printer_ip, port=printer_port)
                    ctx.sync.trigger_async_push()
                    self._send_json({"ok": True, **res, "status": self._status_payload()})
                    return

                if path == "/api/pos/cash-count":
                    total_counted = float(str(body.get("total_counted") or 0).replace(",", "."))
                    res = ctx.db.record_cash_count(
                        reg_id,
                        user_name=user["name"],
                        total_counted=total_counted,
                    )
                    ctx.sync.trigger_async_push()
                    self._send_json({"ok": True, **res, "status": self._status_payload()})
                    return

                if path == "/api/pos/undo-transaction":
                    target_type = str(body.get("target_type") or "").strip()
                    local_id = int(body.get("id") or 0)
                    target = ctx.db.get_undo_target(reg_id, target_type, local_id)

                    if target.get("has_pending_sync"):
                        res = ctx.db.undo_local_entry(reg_id, target_type, local_id)
                        self._send_json({"ok": True, **res, "status": self._status_payload()})
                        return

                    remote = ctx.sync.undo_remote_entry(
                        target_type,
                        server_id=target.get("server_id"),
                        client_uuid=target.get("client_uuid"),
                    )
                    if remote["status"] == "exported_to_bexio":
                        ctx.db.mark_exported_to_bexio(target_type, local_id)
                        self._send_json(
                            {
                                "ok": False,
                                "error": remote["error"],
                                "exported_to_bexio": True,
                                "status": self._status_payload(),
                            },
                            status=422,
                        )
                        return
                    if remote["status"] == "error":
                        self._send_json(
                            {"ok": False, "error": remote["error"], "status": self._status_payload()},
                            status=422,
                        )
                        return

                    if remote["status"] == "undone":
                        srv_reg = remote.get("cash_register") or {}
                        res = ctx.db.undo_local_entry(
                            reg_id,
                            target_type,
                            local_id,
                            server_already_undone=True,
                            authoritative_balance=srv_reg.get("amount"),
                        )
                    else:
                        # Offline: revert locally and enqueue undo event for server sync
                        res = ctx.db.undo_local_entry(
                            reg_id,
                            target_type,
                            local_id,
                            server_already_undone=False,
                        )
                    self._send_json({"ok": True, **res, "status": self._status_payload()})
                    return

                self._send_json({"ok": False, "error": "Not found"}, status=404)
            except PermissionError as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=401)
            except ValueError as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=422)
            except Exception as exc:
                logger.exception("POST %s failed", path)
                self._send_json({"ok": False, "error": str(exc)}, status=500)

    return PosRequestHandler


class LocalPosServer:
    def __init__(self, ctx: PosAppContext, host: str = "127.0.0.1", port: int = 0):
        self.ctx = ctx
        self._httpd = ThreadingHTTPServer((host, port), make_handler(ctx))
        self.host, self.port = self._httpd.server_address
        self._thread: Optional[threading.Thread] = None

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def start(self) -> None:
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True, name="pos-local-http")
        self._thread.start()

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()

