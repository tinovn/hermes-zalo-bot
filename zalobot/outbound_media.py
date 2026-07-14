# -*- coding: utf-8 -*-
"""Trích & tách URL ảnh Tino-hosted khỏi text trả lời (pure — không import gateway).

MCP tino (get_payment_qr / addfunds_qr / invoice) trả ảnh dưới dạng *link* tới
file PNG host sẵn (https://mcp.tino.vn/media/<key>.png), KHÔNG phải ImageContent
block — nên nếu không xử lý, bot chỉ dán link thô cho khách. Adapter dùng module
này để tách link ảnh ra và gửi native qua sendPhoto (Zalo Bot API chỉ nhận URL
public, không upload bytes).

Regex vừa là bộ trích vừa là allowlist domain: chỉ ảnh *.tino.vn/media/* mới
được gửi native — không cần SSRF guard thêm.
"""
from __future__ import annotations

import re
from typing import List
from urllib.parse import urlparse

TINO_MEDIA_IMG_RE = re.compile(
    r"https?://(?:[\w.-]+\.)?tino\.vn/media/[\w./-]+?\.(?:png|jpe?g|webp|gif)(?:\?[^\s]*)?",
    re.IGNORECASE,
)


def extract_tino_media_images(text: str) -> List[str]:
    """Danh sách URL ảnh Tino trong text — dedupe, giữ thứ tự xuất hiện."""
    if not text or "tino.vn/media/" not in text.lower():
        return []
    seen: set = set()
    out: List[str] = []
    for m in TINO_MEDIA_IMG_RE.finditer(text):
        url = m.group(0).rstrip(".,;)")
        if url not in seen:
            seen.add(url)
            out.append(url)
    return out


def strip_media_urls(text: str, urls: List[str]) -> str:
    """Xoá *urls* + markdown wrapper rỗng còn sót, dọn khoảng trắng thừa."""
    cleaned = text or ""
    for url in urls:
        cleaned = cleaned.replace(url, "")
    cleaned = re.sub(r"!?\[[^\]]*\]\(\s*\)", "", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"[ \t]+\n", "\n", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def is_valid_photo_url(url: str) -> bool:
    """sendPhoto chỉ nhận URL http/https tuyệt đối (không path tương đối/scheme lạ)."""
    try:
        parsed = urlparse(str(url or "").strip())
    except ValueError:
        return False
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)
