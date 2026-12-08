# -*- coding: utf-8 -*-
"""Zalo Bot Platform (official) adapter cho Hermes.

Luồng: Khách Zalo ⇄ Zalo Bot Platform ⇄ (plugin này, POLLING) ⇄ Hermes AI.

- VÀO: long-poll getUpdates (không cần webhook/URL public). Mỗi update trả
  {result:{message, event_name}} → dựng MessageEvent → handle_message() (agent).
- RA: agent trả lời → send() → POST bot-api.zaloplatforms.com/bot<token>/sendMessage.

API chuẩn Telegram. KHÔNG có sendDocument → file gửi ảnh preview + link (xử lý sau).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import urllib.error
import urllib.request
from typing import Any, Dict, Optional

from gateway.platforms.base import (BasePlatformAdapter, MessageEvent,
                                    MessageType, SendResult)
from gateway.session import SessionSource
from gateway.config import Platform

# Loader plugin của Hermes có thể exec adapter.py ngoài package context →
# relative import fail; fallback nạp module con theo đường dẫn file.
def _load_sibling(mod_name: str, file_name: str):
    import importlib.util as _ilu
    import sys as _sys

    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), file_name)
    spec = _ilu.spec_from_file_location(mod_name, path)
    mod = _ilu.module_from_spec(spec)
    # Phải đăng ký vào sys.modules TRƯỚC exec: @dataclass tra cứu
    # sys.modules[cls.__module__] — thiếu là AttributeError NoneType.
    _sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


try:
    from . import outbound_media as _outmedia  # type: ignore
    from . import inbound_media as _inmedia  # type: ignore
except Exception:  # pragma: no cover - phụ thuộc loader
    _outmedia = _load_sibling("zalobot_outbound_media", "outbound_media.py")
    _inmedia = _load_sibling("zalobot_inbound_media", "inbound_media.py")
extract_tino_media_images = _outmedia.extract_tino_media_images
strip_media_urls = _outmedia.strip_media_urls
is_valid_photo_url = _outmedia.is_valid_photo_url
download_photo = _inmedia.download_photo
resolve_media_dir = _inmedia.resolve_media_dir

logger = logging.getLogger(__name__)
PLATFORM = "zalobot"
_API_BASE = "https://bot-api.zaloplatforms.com"

# event_name webhook (chuẩn openclaw/Zalo Bot API). unsupported = voice/file/
# location... — API official KHÔNG kèm payload tải được cho các dạng này.
_EVENT_TEXT = "message.text.received"
_EVENT_IMAGE = "message.image.received"
_EVENT_STICKER = "message.sticker.received"
_EVENT_UNSUPPORTED = "message.unsupported.received"

# Placeholder báo agent khi không có nội dung đọc được — bot CSKH không được
# im lặng khi khách nhắn.
_STICKER_NOTE = "[khách gửi sticker]"
_STICKER_FAIL_NOTE = "[khách gửi sticker — không xem được nội dung]"
_UNSUPPORTED_NOTE = ("[khách gửi tin dạng chưa hỗ trợ (voice/file/...) — kênh này "
                     "không đọc được. Lịch sự xin khách nhắn chữ hoặc gửi ảnh.]")


def _env(*names: str, default: str = "") -> str:
    for n in names:
        v = os.getenv(n)
        if v not in (None, ""):
            return v
    return default


def _strip_command_outside_owner_chats(text: str, chat_id: str) -> str:
    """Lệnh "/..." chỉ có hiệu lực trong ZALOBOT_OWNER_CHATS (chat id, phẩy ngăn cách).

    Hermes phân quyền slash command theo loại chat (DM/nhóm), không theo từng nhóm: owner là
    admin trong nhóm thì gõ lệnh được ở mọi nhóm. Ngoài danh sách → bỏ dấu "/" đầu tin, gateway
    xử lý như tin thường. Không đặt biến → giữ nguyên (hành vi cũ)."""
    owners = {c.strip() for c in _env("ZALOBOT_OWNER_CHATS").split(",") if c.strip()}
    stripped = text.lstrip()
    if not owners or str(chat_id) in owners or not stripped.startswith("/"):
        return text
    return stripped.lstrip("/")


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    """Đọc env số nguyên; giá trị rác/quá nhỏ → default (không crash __init__)."""
    try:
        v = int(_env(name, default=str(default)) or default)
    except ValueError:
        logger.warning("[zalobot] %s không phải số — dùng mặc định %d", name, default)
        return default
    return v if v >= minimum else default


class ZaloBotAdapter(BasePlatformAdapter):
    """Adapter nối Hermes vào Zalo Bot Platform official qua webhook + HTTP API."""

    # send() tự cắt theo giới hạn 2000 ký tự của Zalo: gateway giao nguyên tin trả lời.
    splits_long_messages = True

    def __init__(self, config, **kwargs):
        super().__init__(config=config, platform=Platform(PLATFORM))
        extra = getattr(config, "extra", {}) or {}

        self.token = _env("ZALOBOT_TOKEN") or str(extra.get("token", ""))
        # timeout long-poll (giây) — server chờ tới khi có tin hoặc hết timeout (trả 408).
        self.poll_timeout = _env_int("ZALOBOT_POLL_TIMEOUT", 25)
        # Ảnh inbound: cap dung lượng tải về + thư mục cache local.
        self.media_max_mb = _env_int("ZALOBOT_MEDIA_MAX_MB", 5)
        self.media_dir = resolve_media_dir()
        # Giới hạn số download ảnh song song: download dùng chung thread pool
        # với getUpdates — thả nổi là ảnh dồn/host chậm chiếm hết thread,
        # poll loop đứng hình, khách nhắn text không được nhận.
        self._dl_sem = asyncio.Semaphore(2)

        self._loop = None
        self._connected = False
        self._poll_task = None
        self._stop = False
        # Giữ reference task nền (asyncio chỉ giữ weak ref — task có thể bị GC).
        self._bg_tasks: set = set()

    def _spawn(self, coro) -> None:
        """ensure_future + giữ reference tới khi task xong."""
        task = asyncio.ensure_future(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    @property
    def name(self) -> str:
        return PLATFORM

    @property
    def enforces_own_access_policy(self) -> bool:
        # Bot phục vụ mọi khách → gateway không mặc định chặn.
        return True

    @property
    def is_connected(self) -> bool:
        return self._connected

    # ── VÀO: long-poll getUpdates ──
    async def connect(self, *args, **kwargs) -> bool:  # Hermes truyền is_reconnect=...
        if not self.token:
            logger.error("[zalobot] thiếu ZALOBOT_TOKEN")
            return False
        # Fail-fast: token sai thì báo ngay thay vì poll câm lặng.
        try:
            raw = await asyncio.to_thread(self._api, "getMe", {}, 10)
            me = json.loads(raw or b"{}")
            if not me.get("ok"):
                logger.error("[zalobot] getMe thất bại: %s",
                             me.get("description") or me.get("error_code"))
                return False
            account = str((me.get("result") or {}).get("account_name") or "?")
            logger.warning("[zalobot] bot '%s' xác thực OK", account)
        except Exception as e:
            logger.error("[zalobot] getMe lỗi (token sai hoặc mạng?): %s", e)
            return False
        await self._clear_webhook_if_any()
        self._loop = asyncio.get_running_loop()
        self._stop = False
        self._poll_task = asyncio.create_task(self._poll_loop())
        self._connected = True
        logger.warning("[zalobot] polling getUpdates (timeout=%ds) đã chạy", self.poll_timeout)
        return True

    async def _clear_webhook_if_any(self) -> None:
        """Polling và webhook loại trừ nhau — webhook tồn đọng làm getUpdates
        không bao giờ có tin. Best-effort: lỗi chỉ log, không chặn poll."""
        try:
            raw = await asyncio.to_thread(self._api, "getWebhookInfo", {}, 10)
            info = json.loads(raw or b"{}")
            if not info.get("ok"):
                # 404 = môi trường không expose webhook API cho bot polling.
                if info.get("error_code") != 404:
                    logger.warning("[zalobot] getWebhookInfo trả lỗi: %s — tiếp tục poll",
                                   info.get("description") or info.get("error_code"))
                return
            url = str((info.get("result") or {}).get("url") or "").strip()
            if not url:
                return
            await asyncio.to_thread(self._api, "deleteWebhook", {}, 10)
            logger.warning("[zalobot] đã xoá webhook %s để long-poll hoạt động", url)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                logger.info("[zalobot] webhook API không khả dụng (404) — bỏ qua")
            else:
                logger.warning("[zalobot] kiểm tra webhook lỗi HTTP %s — tiếp tục poll", e.code)
        except Exception as e:
            logger.warning("[zalobot] kiểm tra webhook lỗi: %s — tiếp tục poll", e)

    async def disconnect(self) -> None:
        self._stop = True
        self._connected = False
        if self._poll_task is not None:
            self._poll_task.cancel()
            self._poll_task = None

    async def _poll_loop(self) -> None:
        """Vòng lặp long-poll: gọi getUpdates liên tục. 408 = không có tin (bình
        thường). Có tin → xử lý. Lỗi mạng → chờ ngắn rồi thử lại."""
        while not self._stop:
            try:
                # timeout API nhận dạng string; HTTP timeout phải dài hơn
                # long-poll để server kịp trả 408 (poll+5 — theo openclaw).
                raw = await asyncio.to_thread(
                    self._api, "getUpdates",
                    {"timeout": str(self.poll_timeout)},
                    self.poll_timeout + 5)
                data = json.loads(raw or b"{}")
            except urllib.error.HTTPError as e:
                # 408 = long-poll timeout (không có tin) → tiếp tục ngay.
                if e.code != 408:
                    logger.warning("[zalobot] getUpdates HTTP %s", e.code)
                    await asyncio.sleep(2)
                continue
            except Exception as e:
                logger.warning("[zalobot] getUpdates lỗi: %s", e)
                await asyncio.sleep(3)
                continue
            if not data.get("ok"):
                # error_code 408 trả trong body (HTTP 200) → không có tin.
                if data.get("error_code") != 408:
                    await asyncio.sleep(1)
                continue
            try:
                self._process_update(data)
            except Exception as e:
                logger.warning("[zalobot] xử lý update lỗi: %s", e)

    def _source_from_msg(self, msg: dict) -> Optional[SessionSource]:
        """SessionSource từ message payload; None = bỏ qua (bot/thiếu chat id)."""
        chat = msg.get("chat") or {}
        frm = msg.get("from") or {}
        cid = str(chat.get("id") or "")
        if not cid or frm.get("is_bot"):
            return None
        chat_type = "group" if str(chat.get("chat_type") or "").upper() == "GROUP" else "dm"
        name = str(frm.get("display_name") or frm.get("name") or "")
        return SessionSource(
            platform=Platform(PLATFORM), chat_id=cid, chat_type=chat_type,
            user_id=str(frm.get("id") or cid),
            user_name=name, chat_name=name,
            message_id=str(msg.get("message_id") or ""),
        )

    def _process_update(self, payload: dict) -> None:
        """Dựng MessageEvent từ 1 update → đẩy vào asyncio loop."""
        result = (payload or {}).get("result") or {}
        event_name = str(result.get("event_name") or "")
        msg = result.get("message") or {}
        if not isinstance(msg, dict):
            return
        source = self._source_from_msg(msg)
        if source is None:
            return

        if event_name == _EVENT_TEXT:
            text = _strip_command_outside_owner_chats(str(msg.get("text") or ""), source.chat_id)
            if not text.strip():
                return
            event = MessageEvent(
                text=text, message_type=MessageType.TEXT, source=source,
                message_id=source.message_id, media_urls=[], media_types=[],
            )
            # Chạy handle_message nền để không chặn vòng poll.
            self._spawn(self._safe_handle(event))
        elif event_name == _EVENT_IMAGE:
            caption = _strip_command_outside_owner_chats(str(msg.get("caption") or ""), source.chat_id)
            # openclaw đọc trường photo_url; một số bản trả photo — nhận cả hai.
            photo = str(msg.get("photo_url") or msg.get("photo") or "")
            if not caption and not photo:
                return
            # Tải ảnh chạy nền — vòng poll vẫn nhận tin kế tiếp.
            self._spawn(self._handle_image_update(source, caption, photo))
        elif event_name == _EVENT_STICKER:
            sticker = str(msg.get("sticker") or "")
            self._spawn(self._handle_sticker_update(source, sticker))
        elif event_name == _EVENT_UNSUPPORTED:
            # Voice/file/... không có payload — báo agent bằng placeholder
            # để bot xin khách nhắn chữ thay vì im lặng.
            event = MessageEvent(
                text=_UNSUPPORTED_NOTE, message_type=MessageType.TEXT,
                source=source, message_id=source.message_id,
                media_urls=[], media_types=[],
            )
            self._spawn(self._safe_handle(event))

    async def _download_media(self, source: SessionSource, url: str):
        """Tải media về cache local (bounded). Trả DownloadedMedia | None.

        id file scope theo chat: message_id kiểu Telegram chỉ unique TRONG
        một chat — trùng giữa các chat là ảnh khách này lẫn sang khách kia.
        Semaphore giữ download không chiếm hết thread pool của getUpdates."""
        name_hint = f"{source.chat_id}.{source.message_id or 'img'}"
        async with self._dl_sem:
            return await asyncio.to_thread(
                download_photo, url, self.media_dir,
                self.media_max_mb * 1024 * 1024, name_hint)

    async def _handle_image_update(self, source: SessionSource, caption: str,
                                   photo_url: str) -> None:
        """Tải ảnh về cache local rồi dispatch. media_urls nhận LOCAL PATH
        (contract gateway — không đưa transport URL cho agent); tải lỗi →
        event vẫn đi với text fallback để agent biết mà hỏi lại khách."""
        text = caption
        media_urls: list = []
        media_types: list = []
        mtype = MessageType.TEXT
        if photo_url:
            dl = await self._download_media(source, photo_url)
            if dl is not None:
                media_urls.append(dl.local_path)
                media_types.append(dl.mime_type)
                mtype = MessageType.PHOTO
            else:
                note = "[ảnh khách gửi không tải được — hỏi khách gửi lại nếu cần]"
                text = f"{caption}\n{note}" if caption else note
        if not text and not media_urls:
            return
        event = MessageEvent(
            text=text, message_type=mtype, source=source,
            message_id=source.message_id,
            media_urls=media_urls, media_types=media_types,
        )
        await self._safe_handle(event)

    async def _handle_sticker_update(self, source: SessionSource,
                                     sticker_url: str) -> None:
        """Sticker = ảnh webp/png trên CDN Zalo — tải như ảnh thường để agent
        'nhìn' được. Trường sticker có thể là ID thay vì URL (tài liệu không
        chắc chắn) → download_photo validate scheme sẽ trả None → fallback
        placeholder, bot vẫn phản hồi khách."""
        media_urls: list = []
        media_types: list = []
        mtype = MessageType.TEXT
        text = _STICKER_FAIL_NOTE
        if sticker_url:
            dl = await self._download_media(source, sticker_url)
            if dl is not None:
                media_urls.append(dl.local_path)
                media_types.append(dl.mime_type)
                mtype = MessageType.PHOTO
                text = _STICKER_NOTE
        event = MessageEvent(
            text=text, message_type=mtype, source=source,
            message_id=source.message_id,
            media_urls=media_urls, media_types=media_types,
        )
        await self._safe_handle(event)

    async def _safe_handle(self, event) -> None:
        try:
            await self.handle_message(event)
        except Exception as e:
            logger.warning("[zalobot] handle_message lỗi: %s", e)

    # ── RA: gửi tin ──
    def _api(self, method: str, body: dict, timeout: int = 30) -> bytes:
        url = f"{_API_BASE}/bot{self.token}/{method}"
        data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(
            url, data=data, method="POST",
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()

    async def send(self, chat_id, content, reply_to=None, metadata=None) -> SendResult:
        """Outbound entry. Link ảnh Tino (QR/invoice) trong reply được tách ra
        gửi thành ảnh native qua sendPhoto; phần text còn lại gửi bình thường.
        Ảnh lỗi không làm mất text (trả kết quả text nếu có)."""
        text = str(content or "").strip()
        images = [u for u in extract_tino_media_images(text) if is_valid_photo_url(u)]
        if images:
            text = strip_media_urls(text, images)
        if not text and not images:
            return SendResult(success=True, message_id="")

        text_result: Optional[SendResult] = None
        for part in _chunks(text):
            text_result = await self._send_text(chat_id, part)
            if not text_result.success:
                break
        img_result: Optional[SendResult] = None
        for url in images:
            img_result = await self._send_photo(chat_id, url)
            if not img_result.success:
                logger.warning("[zalobot] gửi ảnh thất bại (%s) url=%s",
                               img_result.error, url)
        if text_result is not None:
            return text_result
        return img_result or SendResult(success=False, error="empty content")

    async def _send_text(self, chat_id, text: str) -> SendResult:
        try:
            raw = await asyncio.to_thread(
                self._api, "sendMessage", {"chat_id": str(chat_id), "text": text})
            data = json.loads(raw or b"{}")
            if not data.get("ok"):
                return SendResult(success=False,
                                  error=str(data.get("description") or "send failed"),
                                  retryable=True)
            mid = str((data.get("result") or {}).get("message_id") or "")
            return SendResult(success=True, message_id=mid)
        except urllib.error.HTTPError as e:
            return SendResult(success=False, error=f"HTTP {e.code}",
                              retryable=e.code >= 500)
        except Exception as e:
            logger.error("[zalobot] send lỗi: %s", e)
            return SendResult(success=False, error=str(e), retryable=True)

    async def _send_photo(self, chat_id, photo_url: str, caption: str = "") -> SendResult:
        """Gửi ảnh native — sendPhoto chỉ nhận URL public (không upload bytes)."""
        body: Dict[str, Any] = {"chat_id": str(chat_id), "photo": photo_url}
        if caption:
            body["caption"] = caption
        try:
            raw = await asyncio.to_thread(self._api, "sendPhoto", body)
            data = json.loads(raw or b"{}")
            if not data.get("ok"):
                return SendResult(success=False,
                                  error=str(data.get("description") or "sendPhoto failed"),
                                  retryable=True)
            mid = str((data.get("result") or {}).get("message_id") or "")
            return SendResult(success=True, message_id=mid)
        except urllib.error.HTTPError as e:
            return SendResult(success=False, error=f"HTTP {e.code}",
                              retryable=e.code >= 500)
        except Exception as e:
            logger.error("[zalobot] sendPhoto lỗi: %s", e)
            return SendResult(success=False, error=str(e), retryable=True)

    async def send_typing(self, chat_id, metadata: Optional[Dict[str, Any]] = None) -> None:
        """Báo 'đang soạn tin' cho khách trong lúc agent xử lý. Best-effort —
        gateway gọi hook này trước khi trả lời; lỗi không được chặn luồng."""
        try:
            await asyncio.to_thread(
                self._api, "sendChatAction",
                {"chat_id": str(chat_id), "action": "typing"}, 5)
        except Exception as e:
            logger.debug("[zalobot] send_typing lỗi (bỏ qua): %s", e)

    async def get_chat_info(self, chat_id: str) -> Dict[str, Any]:
        return {"name": f"zalo-{chat_id}", "type": "dm", "id": str(chat_id)}


# ── plugin entry ──
_ADAPTER = None


def _mk_adapter(cfg):
    global _ADAPTER
    _ADAPTER = ZaloBotAdapter(cfg)
    return _ADAPTER


def check_requirements() -> bool:
    return bool(_env("ZALOBOT_TOKEN"))


def validate_config(cfg) -> bool:
    return True


def is_connected(config=None) -> bool:
    """Adapter sống trong tiến trình này đã kết nối (registry gọi kèm config)."""
    return bool(_ADAPTER and _ADAPTER.is_connected)


_RAW_CHAT_ID = re.compile(r"zgr-[0-9a-f]{8,64}|[0-9a-f]{16,64}")


def parse_target_ref(ref: str):
    """`zalobot:<chat id>` → (chat_id, None) không cần channel directory (dựng lại mỗi 5 phút,
    nhóm mới tạo chưa có). Nhóm: `zgr-<hex>`, DM: `<hex>`. Tên/#kênh → None để directory xử lý."""
    ref = str(ref or "").strip()
    return (ref, None) if _RAW_CHAT_ID.fullmatch(ref) else None


def config_connected(config=None) -> bool:
    """'Đã cấu hình' cho preflight cron / danh sách kênh: có token là đủ, kể cả
    ở tiến trình không chạy adapter (cron, hermes send)."""
    extra = getattr(config, "extra", None) or {}
    return bool(_env("ZALOBOT_TOKEN") or extra.get("token"))


# Zalo Bot API giới hạn 2000 ký tự/tin.
_MAX_LEN = 2000


def _chunks(text: str, limit: int = _MAX_LEN):
    """Cắt text thành đoạn <= limit, ưu tiên cắt ở xuống dòng."""
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        cut = cut if cut > 0 else limit
        yield text[:cut]
        text = text[cut:].lstrip("\n")
    if text:
        yield text


async def _standalone_send(pconfig, chat_id, message, *, thread_id=None,
                           media_files=None, force_document=False, **kwargs) -> dict:
    """Gửi khi không có adapter sống cùng tiến trình (`hermes send`, cron chạy riêng).
    Chỉ gửi text (media_files bỏ qua); live adapter vẫn là đường chính trong gateway."""
    if not _env("ZALOBOT_TOKEN"):
        return {"error": "ZALOBOT_TOKEN chưa cấu hình"}
    adapter = ZaloBotAdapter(pconfig)
    result = await adapter.send(chat_id, str(message or ""))
    if not result.success:
        return {"error": result.error or "send failed"}
    return {"success": True, "message_id": result.message_id or ""}


def register(ctx):
    """Plugin entry point."""
    kwargs = dict(
        name=PLATFORM,
        label="Zalo Bot",
        adapter_factory=_mk_adapter,
        check_fn=check_requirements,
        validate_config=validate_config,
        is_connected=is_connected,
        required_env=["ZALOBOT_TOKEN"],
        install_hint="Cần ZALOBOT_TOKEN (Zalo Bot Platform). Adapter dùng long-poll "
                     "getUpdates — không cần webhook/URL public.",
        emoji="🤖",
        pii_safe=True,
        # Zalo Bot API giới hạn 2000 ký tự/tin — gateway tự chunk theo giá trị này.
        max_message_length=_MAX_LEN,
        # Gửi ngoài tiến trình gateway: `hermes send --to zalobot:<chat_id>`, cron riêng.
        standalone_sender_fn=_standalone_send,
        # Preflight cron hỏi "đã cấu hình chưa" — không được phụ thuộc adapter sống.
        config_connected_fn=config_connected,
        # Chat id thô (zgr-… / uid) gửi được ngay, không chờ channel directory.
        parse_target_ref_fn=parse_target_ref,
        # Bot phục vụ mọi khách: cho phép tất cả khi ZALOBOT_ALLOW_ALL_USERS=true.
        allow_all_env="ZALOBOT_ALLOW_ALL_USERS",
        allowed_users_env="ZALOBOT_ALLOWED_USERS",
        platform_hint=(
            "Bạn đang trả lời khách qua Zalo (Zalo Bot chính thức). Trả lời ngắn gọn, "
            "thân thiện, đúng vai nhân viên tư vấn (thương hiệu/dự án theo persona của "
            "deployment). KHÔNG markdown nặng. "
            "KHÔNG tự nhận là AI/bot — chỉ là nhân viên tư vấn. Link ảnh tino.vn/media "
            "(QR thanh toán, invoice) sẽ tự gửi thành ảnh cho khách — cứ để nguyên link "
            "trong câu trả lời. File khác (docx/pdf) chưa gửi đính kèm được — gửi link tải."
        ),
    )
    try:
        ctx.register_platform(**kwargs)
    except TypeError:
        for k in ("parse_target_ref_fn", "config_connected_fn", "standalone_sender_fn", "platform_hint", "max_message_length", "pii_safe", "emoji",
                  "install_hint", "required_env", "is_connected", "validate_config"):
            kwargs.pop(k, None)
        ctx.register_platform(**kwargs)
    logger.warning("[zalobot] platform registered")
