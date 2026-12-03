#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_BIN="${SCRIPT_DIR}/kassorama-pos"
ICON_PATH="${SCRIPT_DIR}/kassorama_pos/web/icon.svg"
APPS_DIR="${HOME}/.local/share/applications"
DESKTOP_FILE="${APPS_DIR}/kassorama-pos.desktop"

chmod +x "${APP_BIN}"
mkdir -p "${APPS_DIR}"

cat > "${DESKTOP_FILE}" <<EOF
[Desktop Entry]
Version=1.0
Type=Application
Name=Kassorama POS
Comment=Standalone Offline-Capable Kassorama Point of Sale
Exec=${APP_BIN}
Icon=${ICON_PATH}
Terminal=false
Categories=Office;Finance;
StartupWMClass=kassorama-pos
EOF

chmod +x "${DESKTOP_FILE}"
echo "Installed Linux Mint application entry: ${DESKTOP_FILE}"

if [ -d "${HOME}/Desktop" ]; then
  cp "${DESKTOP_FILE}" "${HOME}/Desktop/kassorama-pos.desktop"
  chmod +x "${HOME}/Desktop/kassorama-pos.desktop"
  echo "Also copied shortcut to ${HOME}/Desktop/kassorama-pos.desktop"
fi

