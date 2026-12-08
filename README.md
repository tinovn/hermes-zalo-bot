# Hermes Zalo Bot Plugin

Platform adapter nối **Hermes Agent** vào **Zalo Bot Platform CHÍNH THỨC**
(`bot-api.zaloplatforms.com`) — API chuẩn kiểu Telegram Bot.

Ổn định, **không rủi ro khoá tài khoản** như zca-js (Zalo Web unofficial). Dùng
**long-poll `getUpdates`** — không cần webhook/URL public/domain HTTPS.

## Tính năng

- Nhận tin **text** + **ảnh** + **sticker** từ khách (media tải về cache local,
  cap dung lượng, xác nhận magic bytes trước khi đưa cho agent).
- **Voice/file** (API không kèm payload): agent nhận placeholder để lịch sự xin
  khách nhắn chữ — bot không im lặng.
- Gửi tin **text** trả lời (gateway tự chunk theo giới hạn 2000 ký tự của Zalo).
- Gửi **ảnh native**: link ảnh `tino.vn/media/*` trong câu trả lời (QR thanh
  toán, invoice) tự tách ra gửi thành ảnh qua `sendPhoto`.
- Báo **"đang soạn tin"** (`sendChatAction`) trong lúc agent xử lý.
- Startup an toàn: `getMe` xác thực token fail-fast; tự xoá webhook tồn đọng
  (polling và webhook loại trừ nhau).
- Chạy song song hoặc thay `zalo-personal` (zca-js).

⚠️ **Giới hạn API official**: chưa hỗ trợ `sendDocument` → **KHÔNG gửi được file
đính kèm** (docx/pdf). Nếu cần gửi file, dùng link tải. (zca-js gửi file được —
cân nhắc khi chọn.)

## Cài đặt

1. Tạo bot tại [Zalo Bot Platform](https://bot.zapps.me/docs/build-your-bot/) → lấy **Bot Token**.
2. Copy plugin vào Hermes:
   ```bash
   git clone git@github.com:tinovn/hermes-zalo-bot.git
   cp -r hermes-zalo-bot/zalobot ~/.hermes/plugins/zalobot
   # hoặc: bash hermes-zalo-bot/install.sh
   ```
3. Set token vào Hermes `.env` (thường `/opt/hermes/.env`):
   ```
   ZALOBOT_TOKEN=<bot-token>
   ZALOBOT_ALLOW_ALL_USERS=true      # bot phục vụ mọi khách
   # ZALOBOT_POLL_TIMEOUT=25         # (tuỳ chọn) timeout long-poll giây
   # ZALOBOT_MEDIA_MAX_MB=5          # (tuỳ chọn) cap ảnh inbound
   # ZALOBOT_MEDIA_DIR=/opt/data/zalobot/media-cache  # (tuỳ chọn)
   ```
4. Bật plugin + platform trong `~/.hermes/config.yaml`:
   ```yaml
   plugins:
     enabled:
       - zalobot
   platforms:
     zalobot:
       enabled: true
   ```
5. Restart: `systemctl restart hermes-gateway`
6. Kiểm tra log: `journalctl -u hermes-gateway | grep zalobot`
   → thấy `[zalobot] bot '<tên bot>' xác thực OK` rồi
   `[zalobot] polling getUpdates (timeout=25s) đã chạy`.

## Cấu trúc

```
zalobot/
├── __init__.py         # from .adapter import register
├── plugin.yaml         # manifest (name, kind: platform, requires_env)
├── adapter.py          # ZaloBotAdapter (connect/disconnect/send/send_typing)
├── outbound_media.py   # trích/tách URL ảnh tino.vn/media khỏi reply (pure)
└── inbound_media.py    # tải ảnh/sticker inbound về cache, cap + magic sniff (pure)
```

## Env

| Biến | Bắt buộc | Mô tả |
|---|---|---|
| `ZALOBOT_TOKEN` | ✅ | Bot Token (giữ bí mật — ai có token điều khiển được bot) |
| `ZALOBOT_ALLOW_ALL_USERS` | — | `true` = cho mọi khách chat (bot CSKH). Không set = chỉ user trong allowlist |
| `ZALOBOT_ALLOWED_USERS` | — | Danh sách Zalo user id (phẩy ngăn) được phép, nếu không allow-all |
| `ZALOBOT_POLL_TIMEOUT` | — | Timeout long-poll getUpdates (giây, mặc định 25) |
| `ZALOBOT_MEDIA_MAX_MB` | — | Cap dung lượng ảnh inbound tải về (MB, mặc định 5) |
| `ZALOBOT_MEDIA_DIR` | — | Thư mục cache ảnh inbound (mặc định `/opt/data/zalobot/media-cache`) |
| `ZALOBOT_OWNER_CHATS` | — | Chat id (phẩy ngăn; nhóm dạng `zgr-…`, DM = user id) duy nhất được gõ lệnh `/…`. Chat khác: bỏ dấu `/` đầu tin → xử lý như tin thường. Không set = không giới hạn (hành vi cũ) |

### Chỉ nhóm owner điều khiển bot

Hermes phân quyền lệnh theo loại chat (DM / nhóm), không theo từng nhóm: owner là admin trong
nhóm thì gõ lệnh được ở mọi nhóm. Khoá vào một nhóm:

```bash
ZALOBOT_OWNER_CHATS=zgr-<id nhóm owner>          # ~/.hermes/.env
hermes config set platforms.zalobot.extra.allow_admin_from '["0"]'               # DM: không ai admin
hermes config set platforms.zalobot.extra.group_allow_admin_from '["<uid owner>"]'
```

Lệnh chỉ chạy khi **cả hai** đúng: người gõ là admin của Hermes và chat nằm trong `ZALOBOT_OWNER_CHATS`.

## Tests

```bash
python3 -m pytest tests/ -q
```

Tests chỉ chạy trên pure logic (`outbound_media`, `inbound_media`) — không cần
Hermes gateway, không gọi mạng.

## API tham chiếu

Base: `https://bot-api.zaloplatforms.com/bot<TOKEN>/<method>`. Method dùng:
`getMe`, `getUpdates` (long-poll, trả 1 update/call, 408 = không có tin),
`sendMessage`, `sendPhoto` (chỉ nhận URL public), `sendChatAction`,
`getWebhookInfo`, `deleteWebhook`. Chuẩn Telegram Bot API.
