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
import urllib.error
import urllib.request
from typing import Any, Dict, Optional

from gateway.platforms.base import (BasePlatformAdapter, MessageEvent,
                                    MessageType, SendResult)
from gateway.session import SessionSource
from gateway.config import Platform

logger = logging.getLogger(__name__)
PLATFORM = "zalobot"
_API_BASE = "https://bot-api.zaloplatforms.com"

# event_name webhook → có xử lý được không (text/image xử lý; còn lại bỏ qua nhẹ).
_EVENT_TEXT = "message.text.received"
_EVENT_IMAGE = "message.image.received"


def _env(*names: str, default: str = "") -> str:
    for n in names:
        v = os.getenv(n)
        if v not in (None, ""):
            return v
    return default


class ZaloBotAdapter(BasePlatformAdapter):
    """Adapter nối Hermes vào Zalo Bot Platform official qua webhook + HTTP API."""

    def __init__(self, config, **kwargs):
        super().__init__(config=config, platform=Platform(PLATFORM))
        extra = getattr(config, "extra", {}) or {}

        self.token = _env("ZALOBOT_TOKEN") or str(extra.get("token", ""))
        # timeout long-poll (giây) — server chờ tới khi có tin hoặc hết timeout (trả 408).
        self.poll_timeout = int(_env("ZALOBOT_POLL_TIMEOUT", default="25") or "25")

        self._loop = None
        self._connected = False
        self._poll_task = None
        self._stop = False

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
        self._loop = asyncio.get_running_loop()
        self._stop = False
        self._poll_task = asyncio.create_task(self._poll_loop())
        self._connected = True
        logger.warning("[zalobot] polling getUpdates (timeout=%ds) đã chạy", self.poll_timeout)
        return True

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
                raw = await asyncio.to_thread(
                    self._api, "getUpdates", {"timeout": self.poll_timeout})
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

    def _process_update(self, payload: dict) -> None:
        """Dựng MessageEvent từ 1 update → đẩy vào asyncio loop."""
        result = (payload or {}).get("result") or {}
        event_name = str(result.get("event_name") or "")
        msg = result.get("message") or {}
        if not isinstance(msg, dict):
            return
        chat = msg.get("chat") or {}
        frm = msg.get("from") or {}
        cid = str(chat.get("id") or "")
        if not cid or frm.get("is_bot"):
            return
        chat_type = "group" if str(chat.get("chat_type") or "").upper() == "GROUP" else "dm"
        mid = str(msg.get("message_id") or "")

        text = ""
        media_urls, media_types = [], []
        mtype = MessageType.TEXT
        if event_name == _EVENT_TEXT:
            text = str(msg.get("text") or "")
        elif event_name == _EVENT_IMAGE:
            text = str(msg.get("caption") or "")
            photo = str(msg.get("photo") or "")
            if photo:
                media_urls.append(photo)
                media_types.append("image")
                mtype = MessageType.PHOTO
        else:
            return  # sticker/voice/unsupported → chưa xử lý

        if not text and not media_urls:
            return

        source = SessionSource(
            platform=Platform(PLATFORM), chat_id=cid, chat_type=chat_type,
            user_id=str(frm.get("id") or cid),
            user_name=str(frm.get("display_name") or ""),
            chat_name=str(frm.get("display_name") or ""),
            message_id=mid,
        )
        event = MessageEvent(
            text=text, message_type=mtype, source=source, message_id=mid,
            media_urls=media_urls, media_types=media_types,
        )
        # Chạy handle_message nền để không chặn vòng poll (tin kế tiếp vẫn nhận được).
        asyncio.ensure_future(self._safe_handle(event))

    async def _safe_handle(self, event) -> None:
        try:
            await self.handle_message(event)
        except Exception as e:
            logger.warning("[zalobot] handle_message lỗi: %s", e)

    # ── RA: gửi tin ──
    def _api(self, method: str, body: dict) -> bytes:
        url = f"{_API_BASE}/bot{self.token}/{method}"
        data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(
            url, data=data, method="POST",
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.read()

    async def send(self, chat_id, content, reply_to=None, metadata=None) -> SendResult:
        text = str(content or "").strip()
        if not text:
            return SendResult(success=True, message_id="")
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


def is_connected() -> bool:
    return bool(_ADAPTER and _ADAPTER.is_connected)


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
        max_message_length=0,
        # Bot phục vụ mọi khách: cho phép tất cả khi ZALOBOT_ALLOW_ALL_USERS=true.
        allow_all_env="ZALOBOT_ALLOW_ALL_USERS",
        allowed_users_env="ZALOBOT_ALLOWED_USERS",
        platform_hint=(
            "Bạn đang trả lời khách qua Zalo (Zalo Bot chính thức). Trả lời ngắn gọn, "
            "thân thiện, đúng vai nhân viên tư vấn Tino. KHÔNG markdown nặng. "
            "KHÔNG tự nhận là AI/bot — chỉ là nhân viên tư vấn. Chưa gửi được file "
            "đính kèm qua kênh này — nếu khách cần file, gửi link tải hoặc ảnh."
        ),
    )
    try:
        ctx.register_platform(**kwargs)
    except TypeError:
        for k in ("platform_hint", "max_message_length", "pii_safe", "emoji",
                  "install_hint", "required_env", "is_connected", "validate_config"):
            kwargs.pop(k, None)
        ctx.register_platform(**kwargs)
    logger.warning("[zalobot] platform registered")
