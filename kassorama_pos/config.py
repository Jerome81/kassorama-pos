"""Configuration loader/saver for Kassorama POS."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional


def get_config_dir() -> Path:
    override = os.environ.get("KASSORAMA_POS_CONFIG_DIR")
    if override:
        path = Path(override)
    else:
        xdg = os.environ.get("XDG_CONFIG_HOME")
        base = Path(xdg) if xdg else Path.home() / ".config"
        path = base / "kassorama-pos"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_data_dir() -> Path:
    override = os.environ.get("KASSORAMA_POS_DATA_DIR")
    if override:
        path = Path(override)
    else:
        xdg = os.environ.get("XDG_DATA_HOME")
        base = Path(xdg) if xdg else Path.home() / ".local" / "share"
        path = base / "kassorama-pos"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_images_dir() -> Path:
    path = get_data_dir() / "images"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_db_path() -> Path:
    return get_data_dir() / "pos.db"


@dataclass
class PosConfig:
    server_url: str = "http://127.0.0.1:3000"
    api_token: str = ""
    cash_register_id: Optional[int] = None
    terminalorama_url: str = "http://127.0.0.1:8080"
    printer_ip_override: str = ""
    printer_port_override: Optional[int] = None
    terminal_ip_override: str = ""
    terminal_port_override: Optional[int] = None
    fullscreen: bool = True
    sync_interval_seconds: int = 30

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def config_file(cls) -> Path:
        return get_config_dir() / "config.json"

    @classmethod
    def load(cls) -> "PosConfig":
        cfg_file = cls.config_file()
        if not cfg_file.exists():
            return cls()
        try:
            raw = json.loads(cfg_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return cls()

        def _opt_int(val):
            if val is None or val == "":
                return None
            try:
                return int(val)
            except (TypeError, ValueError):
                return None

        return cls(
            server_url=str(raw.get("server_url") or "http://127.0.0.1:3000").rstrip("/"),
            api_token=str(raw.get("api_token") or ""),
            cash_register_id=_opt_int(raw.get("cash_register_id")),
            terminalorama_url=str(raw.get("terminalorama_url") or "http://127.0.0.1:8080").rstrip("/"),
            printer_ip_override=str(raw.get("printer_ip_override") or "").strip(),
            printer_port_override=_opt_int(raw.get("printer_port_override")),
            terminal_ip_override=str(raw.get("terminal_ip_override") or "").strip(),
            terminal_port_override=_opt_int(raw.get("terminal_port_override")),
            fullscreen=bool(raw.get("fullscreen", True)),
            sync_interval_seconds=max(5, int(raw.get("sync_interval_seconds", 30) or 30)),
        )

    def save(self) -> None:
        self.server_url = self.server_url.strip().rstrip("/")
        self.terminalorama_url = self.terminalorama_url.strip().rstrip("/")
        self.printer_ip_override = self.printer_ip_override.strip()
        self.terminal_ip_override = self.terminal_ip_override.strip()
        cfg_file = self.config_file()
        tmp = cfg_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")
        tmp.replace(cfg_file)

