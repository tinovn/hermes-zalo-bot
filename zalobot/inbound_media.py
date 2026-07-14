# -*- coding: utf-8 -*-
"""Tải ảnh inbound từ Zalo về cache local (pure — không import gateway).

Gateway Hermes tiêu thụ ``media_urls`` dạng LOCAL PATH (contract kiểm chứng từ
plugin zalo-personal: chỉ đưa local path, không đưa transport URL cho agent).
URL photo của Zalo Bot Platform có hạn dùng ngắn nên phải tải ngay khi nhận
update, có giới hạn dung lượng + timeout để host treo/file lớn không nghẽn bot.

``sniff_image_bytes`` / ``is_within_root`` vendor từ
hermes-zalo-plugin/inbound_media.py (module gốc cũng thuần, không import Hermes).
"""
from __future__ import annotations

import logging
import os
import re
import time
import urllib.request
from dataclasses import dataclass
from typing import Callable, Optional, Tuple
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

DEFAULT_MEDIA_DIR = "/opt/data/zalobot/media-cache"
_CHUNK_BYTES = 64 * 1024
_SNIFF_LEN = 32
_CLEANUP_MAX_AGE_S = 7 * 24 * 3600


def resolve_media_dir(env: Optional[dict] = None) -> str:
    """Thư mục cache ảnh inbound; tách khỏi /opt/data/zalo của zca-js."""
    env = env if env is not None else os.environ
    v = str(env.get("ZALOBOT_MEDIA_DIR") or "").strip()
    return v or DEFAULT_MEDIA_DIR


# ─── Vendored helpers (magic-byte sniff là nguồn sự thật, không tin URL/header) ───

def sniff_image_bytes(head: Optional[bytes]) -> Optional[Tuple[str, str]]:
    """Trả ``(mime, ext)`` nếu bytes đầu là ảnh JPEG/PNG/GIF/WebP, else None."""
    if not head or len(head) < 12:
        return None
    b = head
    if b[0] == 0xFF and b[1] == 0xD8 and b[2] == 0xFF:
        return ("image/jpeg", "jpg")
    if (
        b[0] == 0x89 and b[1] == 0x50 and b[2] == 0x4E and b[3] == 0x47
        and b[4] == 0x0D and b[5] == 0x0A and b[6] == 0x1A and b[7] == 0x0A
    ):
        return ("image/png", "png")
    if (
        b[0] == 0x47 and b[1] == 0x49 and b[2] == 0x46 and b[3] == 0x38
        and b[4] in (0x37, 0x39) and b[5] == 0x61
    ):
        return ("image/gif", "gif")
    if (
        b[0] == 0x52 and b[1] == 0x49 and b[2] == 0x46 and b[3] == 0x46
        and b[8] == 0x57 and b[9] == 0x45 and b[10] == 0x42 and b[11] == 0x50
    ):
        return ("image/webp", "webp")
    return None


def is_within_root(root: str, target: str) -> bool:
    """True khi ``target`` resolve nằm trong ``root`` (chặn path escape)."""
    try:
        root_r = os.path.realpath(root)
        tgt_r = os.path.realpath(target)
    except (OSError, ValueError):
        return False
    return tgt_r == root_r or tgt_r.startswith(root_r + os.sep)


# ─── Download có cap + sniff ─────────────────────────────────────────────────

@dataclass
class DownloadedMedia:
    local_path: str
    mime_type: str
    size: int


def download_photo(
    url: str,
    dest_dir: str,
    max_bytes: int,
    message_id: str = "",
    timeout: int = 30,
    opener: Optional[Callable] = None,
) -> Optional[DownloadedMedia]:
    """Tải ảnh về ``dest_dir``; trả None khi URL xấu / quá cap / không phải ảnh.

    - Đọc stream theo chunk, abort ngay khi vượt ``max_bytes`` (không tin
      Content-Length — redirect/host lạ có thể khai sai).
    - Đuôi file lấy từ magic bytes, không lấy từ URL.
    - ``opener`` cho tests inject fake response (context manager có .read()).
    """
    try:
        parsed = urlparse(str(url or "").strip())
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None

    try:
        os.makedirs(dest_dir, mode=0o700, exist_ok=True)
    except OSError as e:
        logger.warning("[zalobot] không tạo được media dir %s: %s", dest_dir, e)
        return None
    _cleanup_old_files(dest_dir)

    open_fn = opener or (lambda u: urllib.request.urlopen(u, timeout=timeout))
    safe_id = re.sub(r"[^\w.-]", "_", str(message_id or "img")) or "img"
    # Token unique mỗi lần gọi: message_id có thể rỗng hoặc trùng giữa các chat
    # (chuẩn Telegram: unique theo chat, không global) — nhiều download song song
    # mà trùng tên là ảnh khách này đè ảnh khách kia.
    token = os.urandom(4).hex()
    tmp_path = os.path.join(dest_dir, f".tmp-{safe_id}-{token}")
    try:
        head = b""
        total = 0
        with open_fn(url) as resp, open(tmp_path, "wb") as out:
            while True:
                chunk = resp.read(_CHUNK_BYTES)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError(f"vượt giới hạn {max_bytes} bytes")
                if len(head) < _SNIFF_LEN:
                    head += chunk[: _SNIFF_LEN - len(head)]
                out.write(chunk)
        sniff = sniff_image_bytes(head)
        if not sniff:
            raise ValueError("nội dung không phải ảnh (magic bytes)")
        mime, ext = sniff
        final_path = os.path.join(dest_dir, f"{safe_id}-{token}.{ext}")
        if not is_within_root(dest_dir, final_path):
            raise ValueError("path escape")
        os.replace(tmp_path, final_path)
        return DownloadedMedia(local_path=final_path, mime_type=mime, size=total)
    except Exception as e:
        logger.warning("[zalobot] tải ảnh inbound lỗi: %s", e)
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        return None


def _cleanup_old_files(dest_dir: str) -> None:
    """Best-effort: xoá file cache cũ hơn 7 ngày để disk không phình."""
    try:
        now = time.time()
        for name in os.listdir(dest_dir):
            path = os.path.join(dest_dir, name)
            try:
                if os.path.isfile(path) and now - os.path.getmtime(path) > _CLEANUP_MAX_AGE_S:
                    os.remove(path)
            except OSError:
                continue
    except OSError:
        pass
