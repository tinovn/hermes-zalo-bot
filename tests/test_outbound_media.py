# -*- coding: utf-8 -*-
"""Tests cho zalobot/outbound_media.py (trích/tách URL ảnh Tino).

Nạp module bằng importlib theo file path — import ``zalobot`` package sẽ chạy
``__init__.py`` → import adapter → import ``gateway.*`` (chỉ có trên VPS).
"""
import importlib.util
import os

_MOD_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "zalobot", "outbound_media.py")
_spec = importlib.util.spec_from_file_location("zalobot_outbound_media", _MOD_PATH)
om = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(om)

QR = "https://mcp.tino.vn/media/qr-abc123.png"


class TestExtractTinoMediaImages:
    def test_no_url(self):
        assert om.extract_tino_media_images("xin chào") == []

    def test_empty(self):
        assert om.extract_tino_media_images("") == []

    def test_single_url(self):
        assert om.extract_tino_media_images(f"QR đây: {QR} nhé") == [QR]

    def test_query_string_kept(self):
        url = f"{QR}?v=2"
        assert om.extract_tino_media_images(f"link {url}") == [url]

    def test_dedupe_preserves_order(self):
        u2 = "https://tino.vn/media/inv/9.jpg"
        text = f"{QR} rồi {u2} rồi lặp {QR}"
        assert om.extract_tino_media_images(text) == [QR, u2]

    def test_all_extensions(self):
        for ext in ("png", "jpg", "jpeg", "webp", "gif"):
            url = f"https://mcp.tino.vn/media/x.{ext}"
            assert om.extract_tino_media_images(url) == [url], ext

    def test_trailing_punctuation_stripped(self):
        assert om.extract_tino_media_images(f"xem {QR}.") == [QR]
        assert om.extract_tino_media_images(f"(ảnh: {QR})") == [QR]

    def test_non_tino_domain_ignored(self):
        assert om.extract_tino_media_images("https://evil.com/media/x.png") == []

    def test_non_image_extension_ignored(self):
        assert om.extract_tino_media_images("https://mcp.tino.vn/media/x.pdf") == []


class TestStripMediaUrls:
    def test_mid_sentence_no_double_space(self):
        text = f"QR đây: {QR} vui lòng chuyển khoản."
        out = om.strip_media_urls(text, [QR])
        assert "  " not in out
        assert "tino.vn" not in out

    def test_url_only_becomes_empty(self):
        assert om.strip_media_urls(QR, [QR]) == ""

    def test_own_line_no_blank_gap(self):
        text = f"Đơn hàng đã tạo.\n\n{QR}\n\nCảm ơn anh."
        out = om.strip_media_urls(text, [QR])
        assert "\n\n\n" not in out

    def test_markdown_wrapper_removed(self):
        text = f"![QR thanh toán]({QR})"
        urls = om.extract_tino_media_images(text)
        assert urls == [QR]
        assert om.strip_media_urls(text, urls) == ""

    def test_other_text_untouched(self):
        out = om.strip_media_urls("không có gì để xoá", [QR])
        assert out == "không có gì để xoá"


class TestIsValidPhotoUrl:
    def test_https_ok(self):
        assert om.is_valid_photo_url(QR) is True

    def test_http_ok(self):
        assert om.is_valid_photo_url("http://tino.vn/media/a.png") is True

    def test_rejects_bad_inputs(self):
        for bad in ("", None, "ftp://x/a.png", "/relative/a.png",
                    "tino.vn/media/a.png", "javascript:alert(1)"):
            assert om.is_valid_photo_url(bad) is False, bad
