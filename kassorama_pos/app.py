"""Native Linux Mint GTK 3 + WebKit2GTK desktop application shell for Kassorama POS."""

from __future__ import annotations

import argparse
import logging
import signal
import sys
from pathlib import Path

from .config import PosConfig, get_db_path, get_images_dir
from .db import PosDatabase
from .server import LocalPosServer, PosAppContext
from .sync import SyncManager

logger = logging.getLogger(__name__)


def build_runtime(host: str = "127.0.0.1", port: int = 0):
    config = PosConfig.load()
    db = PosDatabase(get_db_path())
    images_dir = get_images_dir()
    web_dir = Path(__file__).resolve().parent / "web"
    sync = SyncManager(db=db, config=config, images_dir=images_dir)
    ctx = PosAppContext(
        db=db,
        config=config,
        sync=sync,
        images_dir=images_dir,
        web_dir=web_dir,
    )
    server = LocalPosServer(ctx=ctx, host=host, port=port)
    return config, db, sync, ctx, server


def run_gtk_app(url: str, ctx: PosAppContext, *, start_fullscreen: bool = True, debug: bool = False) -> int:
    import gi

    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    gi.require_version("WebKit2", "4.1")
    from gi.repository import Gdk, GLib, Gtk, WebKit2

    window = Gtk.Window(title="Kassorama POS")
    window.set_default_size(1280, 800)
    window.set_position(Gtk.WindowPosition.CENTER)

    icon_path = Path(__file__).resolve().parent / "web" / "icon.svg"
    if icon_path.exists():
        try:
            window.set_icon_from_file(str(icon_path))
        except Exception:
            pass

    webview = WebKit2.WebView()
    settings = webview.get_settings()
    settings.set_enable_developer_extras(bool(debug))
    settings.set_enable_javascript(True)
    settings.set_hardware_acceleration_policy(WebKit2.HardwareAccelerationPolicy.ON_DEMAND)

    if not debug:
        webview.connect("context-menu", lambda *_args: True)

    window.add(webview)

    is_fullscreen = {"value": bool(start_fullscreen)}

    def toggle_fullscreen():
        if is_fullscreen["value"]:
            window.unfullscreen()
            is_fullscreen["value"] = False
        else:
            window.fullscreen()
            is_fullscreen["value"] = True

    ctx.on_toggle_fullscreen = lambda: GLib.idle_add(toggle_fullscreen)

    def on_key_press(_win, event):
        if event.keyval == Gdk.KEY_F11:
            toggle_fullscreen()
            return True
        if debug and event.keyval == Gdk.KEY_F12:
            webview.get_inspector().show()
            return True
        return False

    window.connect("key-press-event", on_key_press)
    window.connect("destroy", Gtk.main_quit)

    webview.load_uri(url)
    window.show_all()
    if start_fullscreen:
        window.fullscreen()

    signal.signal(signal.SIGINT, lambda *_: Gtk.main_quit())
    Gtk.main()
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Kassorama Standalone POS App (Linux Mint)")
    parser.add_argument("--windowed", action="store_true", help="Start in windowed mode instead of fullscreen")
    parser.add_argument("--fullscreen", action="store_true", help="Force fullscreen startup")
    parser.add_argument("--debug", action="store_true", help="Enable WebKit developer inspector & verbose logs")
    parser.add_argument("--headless-port", type=int, default=0, help="Run only the local HTTP server on this port (no GTK window)")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    config, db, sync, ctx, server = build_runtime(port=args.headless_port)
    server.start()
    sync.start_background_loop()
    logger.info("Kassorama POS local backend listening on %s", server.url)

    try:
        if args.headless_port > 0:
            print(f"Kassorama POS local server running at {server.url}")
            signal.pause()
            return 0

        start_fs = config.fullscreen
        if args.windowed:
            start_fs = False
        elif args.fullscreen:
            start_fs = True

        return run_gtk_app(server.url, ctx, start_fullscreen=start_fs, debug=args.debug)
    except KeyboardInterrupt:
        return 0
    finally:
        sync.stop_background_loop()
        server.stop()
        db.close()


if __name__ == "__main__":
    sys.exit(main())

