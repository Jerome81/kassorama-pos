"""Startup sync, local image caching, and background outbox replay for Kassorama POS."""

from __future__ import annotations

import hashlib
import logging
import mimetypes
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urljoin, urlparse

import requests

from .config import PosConfig
from .db import PosDatabase

logger = logging.getLogger(__name__)


class SyncManager:
    def __init__(self, db: PosDatabase, config: PosConfig, images_dir: Path):
        self.db = db
        self.config = config
        self.images_dir = Path(images_dir)
        self.images_dir.mkdir(parents=True, exist_ok=True)

        self._lock = threading.RLock()
        self._sync_op_lock = threading.Lock()
        self.online: bool = False
        self.syncing: bool = False
        self.last_error: Optional[str] = None
        self._stop_event = threading.Event()
        self._bg_thread: Optional[threading.Thread] = None

    def _headers(self, token: Optional[str] = None) -> Dict[str, str]:
        headers = {"Accept": "application/json"}
        tok = (token if token is not None else self.config.api_token).strip()
        if tok:
            headers["X-API-Token"] = tok
            headers["Authorization"] = f"Bearer {tok}"
        return headers

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "online": self.online,
                "syncing": self.syncing,
                "last_synced_at": self.db.get_meta("last_synced_at"),
                "last_error": self.last_error,
                "pending_sync_count": self.db.count_pending_sync_events(),
            }

    def fetch_remote_registers(
        self,
        server_url: Optional[str] = None,
        api_token: Optional[str] = None,
        timeout: tuple[int, int] = (4, 8),
    ) -> List[Dict[str, Any]]:
        base = (server_url or self.config.server_url).strip().rstrip("/")
        if not base:
            raise ValueError("Server-URL fehlt.")
        url = f"{base}/api/v1/pos/registers"
        resp = requests.get(url, headers=self._headers(api_token), timeout=timeout)
        if resp.status_code == 401:
            raise PermissionError("Ungültiger API-Token (401 Unauthorized).")
        resp.raise_for_status()
        body = resp.json()
        if not body.get("ok"):
            raise RuntimeError(body.get("error") or "Serverfehler beim Laden der Kassen.")
        return body.get("registers") or []

    def check_health(self, timeout: tuple[int, int] = (3, 5)) -> bool:
        base = self.config.server_url.strip().rstrip("/")
        if not base:
            with self._lock:
                self.online = False
            return False
        try:
            resp = requests.get(f"{base}/api/v1/pos/health", headers=self._headers(), timeout=timeout)
            ok = resp.status_code == 200 and bool(resp.json().get("ok"))
            with self._lock:
                self.online = ok
                if ok:
                    self.last_error = None
            return ok
        except Exception as exc:
            with self._lock:
                self.online = False
                self.last_error = str(exc)
            return False

    def push_pending_events(self, timeout: tuple[int, int] = (4, 15)) -> Dict[str, Any]:
        """Push queued local sales/withdrawals/transfers/cash counts in chronological order."""
        reg_id = self.config.cash_register_id
        base = self.config.server_url.strip().rstrip("/")
        if not reg_id or not base:
            return {"pushed": 0, "online": False}

        pending = self.db.get_pending_sync_events(limit=100)
        if not pending:
            return {"pushed": 0, "online": self.online}

        events_payload = [
            {
                "client_uuid": ev["client_uuid"],
                "event_type": ev["event_type"],
                "occurred_at": ev["occurred_at"],
                "payload": ev["payload"],
            }
            for ev in pending
        ]

        url = f"{base}/api/v1/pos/sync"
        try:
            resp = requests.post(
                url,
                headers={**self._headers(), "Content-Type": "application/json"},
                json={"cash_register_id": reg_id, "events": events_payload},
                timeout=timeout,
            )
            if resp.status_code == 401:
                with self._lock:
                    self.online = False
                    self.last_error = "Ungültiger API-Token"
                return {"pushed": 0, "online": False, "error": "Unauthorized"}
            resp.raise_for_status()
            body = resp.json()
        except Exception as exc:
            logger.warning("Push sync failed (offline?): %s", exc)
            with self._lock:
                self.online = False
                self.last_error = str(exc)
            return {"pushed": 0, "online": False, "error": str(exc)}

        pushed = 0
        for res in body.get("results") or []:
            c_uuid = res.get("client_uuid")
            status = res.get("status")
            if status in {"synced", "already_synced"}:
                self.db.mark_sync_event_synced(c_uuid, res.get("server_id"))
                pushed += 1
            else:
                self.db.mark_sync_event_error(c_uuid, res.get("error") or "Unbekannter Fehler")

        # Update authoritative cash register balance if queue is now empty
        if self.db.count_pending_sync_events() == 0 and isinstance(body.get("cash_register"), dict):
            srv_amount = body["cash_register"].get("amount")
            if srv_amount is not None:
                self.db.set_primary_register_amount(float(srv_amount))

        with self._lock:
            self.online = True
            self.last_error = None
        return {"pushed": pushed, "online": True}

    def undo_remote_entry(
        self,
        target_type: str,
        *,
        server_id: Optional[int] = None,
        client_uuid: Optional[str] = None,
        timeout: tuple[int, int] = (4, 10),
    ) -> Dict[str, Any]:
        """Request immediate server-side undo for an already-synced order or removal transaction."""
        reg_id = self.config.cash_register_id
        base = self.config.server_url.strip().rstrip("/")
        if not reg_id or not base:
            return {"status": "offline", "error": "Server nicht konfiguriert"}

        url = f"{base}/api/v1/pos/undo"
        try:
            resp = requests.post(
                url,
                headers={**self._headers(), "Content-Type": "application/json"},
                json={
                    "cash_register_id": reg_id,
                    "target_type": target_type,
                    "server_id": server_id,
                    "client_uuid": client_uuid,
                },
                timeout=timeout,
            )
            if resp.status_code == 401:
                with self._lock:
                    self.online = False
                    self.last_error = "Ungültiger API-Token"
                return {"status": "error", "error": "Ungültiger API-Token (401)"}
            if resp.status_code == 422:
                body = resp.json() if resp.content else {}
                with self._lock:
                    self.online = True
                    self.last_error = None
                if body.get("exported_to_bexio"):
                    return {
                        "status": "exported_to_bexio",
                        "error": body.get("error") or "Bereits nach Bexio exportiert.",
                    }
                return {
                    "status": "error",
                    "error": body.get("error") or "Transaktion konnte nicht rückgängig gemacht werden.",
                }
            resp.raise_for_status()
            body = resp.json()
            with self._lock:
                self.online = True
                self.last_error = None
            return {
                "status": "undone",
                "cash_register": body.get("cash_register"),
            }
        except Exception as exc:
            logger.warning("Remote undo failed (offline?): %s", exc)
            with self._lock:
                self.online = False
                self.last_error = str(exc)
            return {"status": "offline", "error": str(exc)}

    def sync_now(self, *, download_images_async: bool = True, timeout: tuple[int, int] = (4, 15)) -> Dict[str, Any]:
        """Full sync: push pending outbox first, then download fresh bootstrap snapshot & cache images."""
        reg_id = self.config.cash_register_id
        base = self.config.server_url.strip().rstrip("/")
        if not reg_id or not base:
            return {"ok": False, "online": False, "configured": False}

        with self._sync_op_lock:
            with self._lock:
                self.syncing = True
            try:
                # 1. Push any queued offline events first so server state is up-to-date
                if self.db.count_pending_sync_events() > 0:
                    self.push_pending_events(timeout=timeout)

                # 2. Download bootstrap snapshot
                url = f"{base}/api/v1/pos/bootstrap"
                resp = requests.get(
                    url,
                    params={"cash_register_id": reg_id},
                    headers=self._headers(),
                    timeout=timeout,
                )
                if resp.status_code == 401:
                    with self._lock:
                        self.online = False
                        self.last_error = "Ungültiger API-Token (401)"
                    return {"ok": False, "online": False, "error": self.last_error}
                resp.raise_for_status()
                data = resp.json()
                if not data.get("ok"):
                    raise RuntimeError(data.get("error") or "Bootstrap fehlgeschlagen")

                self.db.apply_bootstrap(data)

                with self._lock:
                    self.online = True
                    self.last_error = None

                # Cache user avatars synchronously so they are immediately available on the login screen
                # (and safely cached on disk before the server might go offline).
                self.cache_user_images(timeout=(4, 10))

                if download_images_async:
                    t = threading.Thread(
                        target=self.cache_all_images,
                        kwargs={"include_users": False},
                        daemon=True,
                    )
                    t.start()
                else:
                    self.cache_all_images(include_users=False)

                return {"ok": True, "online": True, "status": self.get_status()}
            except Exception as exc:
                logger.warning("Bootstrap sync failed (falling back to offline cache): %s", exc)
                with self._lock:
                    self.online = False
                    self.last_error = str(exc)
                return {"ok": False, "online": False, "error": str(exc), "status": self.get_status()}
            finally:
                with self._lock:
                    self.syncing = False

    def cache_user_images(self, timeout: tuple[int, int] = (4, 10)) -> int:
        """Download and cache user avatar images locally on disk."""
        return self._cache_image_items(self.db.list_user_images_to_cache(), timeout=timeout)

    def cache_all_images(self, timeout: tuple[int, int] = (4, 10), *, include_users: bool = True) -> int:
        """Download and cache user, article & variant images locally on disk."""
        return self._cache_image_items(
            self.db.list_images_to_cache(include_users=include_users),
            timeout=timeout,
        )

    def _cache_image_items(self, items: List[Dict[str, Any]], timeout: tuple[int, int] = (4, 10)) -> int:
        base = self.config.server_url.strip().rstrip("/")
        if not base:
            return 0

        downloaded = 0
        for item in items:
            local_existing = item.get("local_image_path")
            if local_existing and (self.images_dir / local_existing).exists():
                continue

            raw_url = item.get("image_path") or item.get("picture") or ""
            if not raw_url:
                continue
            if raw_url.startswith(("http://", "https://")):
                full_url = raw_url
            else:
                full_url = urljoin(base + "/", raw_url.lstrip("/"))

            try:
                resp = requests.get(full_url, headers=self._headers(), timeout=timeout)
                if resp.status_code != 200 or not resp.content:
                    continue
                ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                ext = mimetypes.guess_extension(ctype) or Path(urlparse(full_url).path).suffix or ".img"
                if ext == ".jpe":
                    ext = ".jpg"
                digest = hashlib.sha1(
                    (item.get("image_checksum") or full_url).encode("utf-8")
                ).hexdigest()[:12]
                filename = f"{item['kind']}_{item['id']}_{digest}{ext}"
                target = self.images_dir / filename
                tmp = target.with_suffix(target.suffix + ".tmp")
                tmp.write_bytes(resp.content)
                tmp.replace(target)
                self.db.update_local_image(item["kind"], int(item["id"]), filename)
                downloaded += 1
            except Exception as exc:
                logger.debug("Skipping image cache for %s #%s: %s", item["kind"], item["id"], exc)
        return downloaded

    def trigger_async_push(self) -> None:
        """Non-blocking outbox push right after completing a sale/withdrawal/cash_count."""
        def _worker():
            with self._sync_op_lock:
                self.push_pending_events()

        threading.Thread(target=_worker, daemon=True).start()

    def start_background_loop(self) -> None:
        if self._bg_thread and self._bg_thread.is_alive():
            return
        self._stop_event.clear()

        def _loop():
            while not self._stop_event.wait(self.config.sync_interval_seconds):
                if not self.config.cash_register_id:
                    continue
                was_online = self.online
                pending = self.db.count_pending_sync_events()
                if pending > 0:
                    res = self.push_pending_events()
                    if res.get("online") and not was_online:
                        # Just came back online -> pull latest catalog/register data too
                        self.sync_now(download_images_async=True)
                else:
                    is_now_online = self.check_health()
                    if is_now_online and not was_online:
                        self.sync_now(download_images_async=True)

        self._bg_thread = threading.Thread(target=_loop, daemon=True, name="pos-sync-loop")
        self._bg_thread.start()

    def stop_background_loop(self) -> None:
        self._stop_event.set()
        if self._bg_thread and self._bg_thread.is_alive():
            self._bg_thread.join(timeout=2)

