# Kassorama POS (Standalone Linux Mint Desktop App)

Native, offline-capable Point of Sale desktop application for **Linux Mint** built with **Python 3 + GTK 3 + WebKit2GTK + SQLite**.

## Features

- **Offline-first operation**: On startup, syncs the cash register configuration (name, sections/Bereiche, cash balance, precreated tabs, hardware settings), active articles, variants, locally cached product images, and user PINs from the Kassorama Rails server. If the server cannot be reached, the app automatically falls back to the last downloaded data and displays an **Offline Mode** indicator.
- **Automatic background sync**: All sales, cash withdrawals, register transfers, and Kassensturz entries are saved locally first (with UUID idempotency) and pushed to the Kassorama server automatically when online or as soon as connectivity returns.
- **Full POS feature parity**:
  - User selection screen with PIN keypad & logout button
  - Prioritized barcode/SKU/name search, section tabs (`Bereiche`), variant selector, free-price items
  - Line-item discounts (CHF / %, 5-Rappen rounding) & order-level discounts
  - Parked orders (precreated tabs, custom names, merge into existing parked order, restore)
  - Payment screen with vouchers (`Gutschein`), tips (`Trinkgeld` + round-up helper), cash (`Barzahlung` with change calculation), and card (`Kartenzahlung`)
  - `Kassensturz` (Swiss CHF notes & coins counter), `Bargeld entnehmen` (including `Transfer an andere Kasse`), and `Transaktionen` (daily grouped history with running balance & receipt reprint)
- **Direct local hardware integration**: Communicates directly with local `printorama` (receipt printing & cash drawer kick) and `terminalorama` (Nexi OPI card terminal pay/abort/reprint) so hardware keeps working even if the Kassorama server is offline.

## Quick Start (Linux Mint)

Linux Mint 22.x already ships with the required packages (`python3`, `python3-gi`, `gir1.2-gtk-3.0`, `gir1.2-webkit2-4.1`, `python3-requests`).

```bash
cd /home/outpost/code/kassorama-pos
./kassorama-pos
```

### CLI Options

- `./kassorama-pos` — Starts fullscreen by default (`F11` toggles fullscreen/windowed)
- `./kassorama-pos --windowed` — Starts in a regular window
- `./kassorama-pos --debug` — Enables WebKit DevTools (`F12`) and debug logging
- `./kassorama-pos --headless-port 8099` — Runs only the local HTTP server on port `8099`

### Install Linux Mint Menu & Desktop Shortcut

```bash
cd /home/outpost/code/kassorama-pos
./install_desktop.sh
```

## Server API Authentication (Optional)

By default, Kassorama's `/api/v1/pos/*` endpoints work without a token on a local network. To require token authentication, set `POS_API_TOKEN` in your Kassorama Rails environment (e.g. `.env.production`) and enter the same token in the Kassorama POS **Einstellungen** screen.

## Data Locations

- **Config**: `~/.config/kassorama-pos/config.json`
- **Local SQLite DB**: `~/.local/share/kassorama-pos/pos.db`
- **Cached Images**: `~/.local/share/kassorama-pos/images/`

## Running Tests

```bash
cd /home/outpost/code/kassorama-pos
python3 -m unittest discover -s tests -v
```

