#!/usr/bin/env bash
# Cài plugin Zalo Bot vào Hermes. Chạy TRÊN VPS Hermes.
# Idempotent — copy plugin, nhắc set env + config. Không tự sửa config/env.
set -euo pipefail

HERMES_HOME="${HERMES_HOME:-/root/.hermes}"
SRC="$(cd "$(dirname "$0")" && pwd)/zalobot"
DEST="$HERMES_HOME/plugins/zalobot"

[ -d "$SRC" ] || { echo "Không thấy $SRC" >&2; exit 1; }
mkdir -p "$DEST"
# Chép mọi module: adapter.py import outbound_media/inbound_media — liệt kê tay là sót.
cp "$SRC"/*.py "$SRC/plugin.yaml" "$DEST/"
python3 -m py_compile "$DEST/adapter.py" && echo "✔ Đã cài plugin zalobot vào $DEST"

echo ""
echo "→ Còn 2 bước thủ công:"
echo "  1) Set env (thường /opt/hermes/.env):"
echo "       ZALOBOT_TOKEN=<bot-token>"
echo "       ZALOBOT_ALLOW_ALL_USERS=true"
echo "  2) Bật trong $HERMES_HOME/config.yaml:"
echo "       plugins.enabled:  - zalobot"
echo "       platforms.zalobot.enabled: true"
echo "→ Rồi: systemctl restart hermes-gateway"
echo "→ Kiểm tra: journalctl -u hermes-gateway | grep zalobot"
