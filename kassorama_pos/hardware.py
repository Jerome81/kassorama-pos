"""Direct HTTP/JSON clients for local Printorama and Terminalorama services."""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

import requests

logger = logging.getLogger(__name__)


class HardwareError(Exception):
    def __init__(
        self,
        message: str,
        *,
        result_code: Optional[int] = None,
        overall_result: Optional[str] = None,
        http_status: Optional[int] = None,
        response_body: Optional[dict] = None,
    ):
        super().__init__(message)
        self.result_code = result_code
        self.overall_result = overall_result
        self.http_status = http_status
        self.response_body = response_body or {}


class PrintoramaClient:
    DEFAULT_PORT = 8081

    @staticmethod
    def _resolve_target(ip: str, port: Optional[int]) -> tuple[str, int, bool]:
        target_ip = (ip or "").strip()
        if not target_ip:
            raise HardwareError("Kein Quittungsdrucker für diese Kasse konfiguriert.")
        target_port = int(port or PrintoramaClient.DEFAULT_PORT)
        is_mock = target_ip.lower() in {"mock", "simulator", "test"}
        if is_mock:
            target_ip = "127.0.0.1"
        return target_ip, target_port, is_mock

    @classmethod
    def print_receipt(
        cls,
        *,
        ip: str,
        port: Optional[int] = DEFAULT_PORT,
        receipt_data: Dict[str, Any],
        timeout: tuple[int, int] = (5, 15),
    ) -> Dict[str, Any]:
        target_ip, target_port, is_mock = cls._resolve_target(ip, port)
        payload = dict(receipt_data or {})
        if is_mock:
            payload["mock"] = True

        url = f"http://{target_ip}:{target_port}/print"
        try:
            resp = requests.post(url, json=payload, timeout=timeout)
        except requests.exceptions.Timeout:
            raise HardwareError(
                f"Zeitüberschreitung bei der Kommunikation mit dem Quittungsdrucker ({target_ip}:{target_port})",
                http_status=504,
            )
        except requests.exceptions.RequestException as exc:
            raise HardwareError(
                f"Drucker-Server ({target_ip}:{target_port}) nicht erreichbar: {exc}",
                http_status=502,
            )

        try:
            body = resp.json()
        except ValueError:
            body = {}

        if resp.status_code == 200 and body.get("success"):
            return body

        msg = (
            body.get("result_message")
            or body.get("error")
            or f"Quittungsdruck fehlgeschlagen (HTTP {resp.status_code})"
        )
        raise HardwareError(msg, http_status=resp.status_code, response_body=body)

    @classmethod
    def open_drawer(
        cls,
        *,
        ip: str,
        port: Optional[int] = DEFAULT_PORT,
        pin: int = 2,
        timeout: tuple[int, int] = (3, 5),
    ) -> Dict[str, Any]:
        target_ip, target_port, is_mock = cls._resolve_target(ip, port)
        params = {"pin": str(pin)}
        if is_mock:
            params["mock"] = "1"

        url = f"http://{target_ip}:{target_port}/open_drawer"
        try:
            resp = requests.get(url, params=params, timeout=timeout)
        except requests.exceptions.Timeout:
            raise HardwareError(
                f"Zeitüberschreitung beim Öffnen der Kassenschublade ({target_ip}:{target_port})",
                http_status=504,
            )
        except requests.exceptions.RequestException as exc:
            raise HardwareError(
                f"Drucker-Server ({target_ip}:{target_port}) nicht erreichbar: {exc}",
                http_status=502,
            )

        try:
            body = resp.json()
        except ValueError:
            body = {}

        if resp.status_code == 200 and body.get("success"):
            return body

        msg = (
            body.get("result_message")
            or body.get("error")
            or f"Kassenschublade konnte nicht geöffnet werden (HTTP {resp.status_code})"
        )
        raise HardwareError(msg, http_status=resp.status_code, response_body=body)

    @classmethod
    def try_open_drawer(cls, *, ip: str, port: Optional[int] = DEFAULT_PORT) -> Optional[Dict[str, Any]]:
        if not (ip or "").strip():
            return None
        try:
            return cls.open_drawer(ip=ip, port=port)
        except Exception as exc:
            logger.warning("Cash drawer open failed (%s:%s): %s", ip, port, exc)
            return None


class TerminaloramaClient:
    DEFAULT_URL = "http://127.0.0.1:8080"
    DEFAULT_TERMINAL_PORT = 4100

    @classmethod
    def _post(
        cls,
        base_url: str,
        path: str,
        payload: Dict[str, Any],
        timeout: tuple[int, int] = (5, 95),
    ) -> Dict[str, Any]:
        base = (base_url or cls.DEFAULT_URL).rstrip("/")
        url = f"{base}{path}"
        try:
            resp = requests.post(url, json=payload, timeout=timeout)
        except requests.exceptions.Timeout:
            raise HardwareError(
                "Zeitüberschreitung bei der Kommunikation mit dem Kartenterminal",
                result_code=-1,
                http_status=504,
            )
        except requests.exceptions.RequestException as exc:
            raise HardwareError(
                f"Terminalorama-Server ({base}) nicht erreichbar: {exc}",
                result_code=-1,
                http_status=502,
            )

        try:
            body = resp.json()
        except ValueError:
            body = {}

        if resp.status_code == 200 and body.get("success"):
            return body

        msg = (
            body.get("result_message")
            or body.get("error")
            or f"Kartenzahlung fehlgeschlagen (HTTP {resp.status_code})"
        )
        raise HardwareError(
            msg,
            result_code=body.get("result_code"),
            overall_result=body.get("overall_result"),
            http_status=resp.status_code,
            response_body=body,
        )

    @classmethod
    def pay(
        cls,
        *,
        base_url: str,
        ip: str,
        port: Optional[int] = DEFAULT_TERMINAL_PORT,
        amount: float,
        currency: str = "CHF",
        reference_number: Optional[str] = None,
        timeout_sec: int = 90,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "ip": ip,
            "port": int(port or cls.DEFAULT_TERMINAL_PORT),
            "amount": round(float(amount), 2),
            "currency": currency,
            "timeout": timeout_sec,
        }
        if reference_number:
            payload["reference_number"] = reference_number
        return cls._post(base_url, "/pay", payload, timeout=(5, timeout_sec + 10))

    @classmethod
    def abort(
        cls,
        *,
        base_url: str,
        ip: str,
        port: Optional[int] = DEFAULT_TERMINAL_PORT,
    ) -> Dict[str, Any]:
        return cls._post(
            base_url,
            "/abort",
            {"ip": ip, "port": int(port or cls.DEFAULT_TERMINAL_PORT)},
            timeout=(5, 15),
        )

    @classmethod
    def reprint(
        cls,
        *,
        base_url: str,
        ip: str,
        port: Optional[int] = DEFAULT_TERMINAL_PORT,
        timeout_sec: int = 30,
    ) -> Dict[str, Any]:
        return cls._post(
            base_url,
            "/reprint",
            {"ip": ip, "port": int(port or cls.DEFAULT_TERMINAL_PORT), "timeout": timeout_sec},
            timeout=(5, timeout_sec + 10),
        )

