# -*- coding: utf-8 -*-
"""Tests cho zalobot/inbound_media.py (tải ảnh inbound có cap + magic sniff).

Nạp module bằng importlib theo file path — tránh chạy ``zalobot/__init__.py``
(import adapter → ``gateway.*`` chỉ có trên VPS). ``download_photo`` nhận
``opener`` inject fake HTTP response, không gọi mạng thật.
"""
import importlib.util
import io
import os
import sys

_MOD_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "zalobot", "inbound_media.py")
_spec = importlib.util.spec_from_file_location("zalobot_inbound_media", _MOD_PATH)
im = importlib.util.module_from_spec(_spec)
# @dataclass tra cứu sys.modules[cls.__module__] — phải đăng ký trước exec.
sys.modules["zalobot_inbound_media"] = im
_spec.loader.exec_module(im)

PNG_HEAD = b"\x89PNG\r\n\x1a\n" + b"\x00" * 8
JPEG_HEAD = b"\xff\xd8\xff\xe0" + b"\x00" * 8
GIF87_HEAD = b"GIF87a" + b"\x00" * 8
GIF89_HEAD = b"GIF89a" + b"\x00" * 8
WEBP_HEAD = b"RIFF\x00\x00\x00\x00WEBP" + b"\x00" * 4


def fake_opener(payload: bytes):
    """Giả lập urlopen: context manager có .read(n)."""
    return lambda url: io.BytesIO(payload)


class TestSniffImageBytes:
    def test_known_formats(self):
        assert im.sniff_image_bytes(PNG_HEAD) == ("image/png", "png")
        assert im.sniff_image_bytes(JPEG_HEAD) == ("image/jpeg", "jpg")
        assert im.sniff_image_bytes(GIF87_HEAD) == ("image/gif", "gif")
        assert im.sniff_image_bytes(GIF89_HEAD) == ("image/gif", "gif")
        assert im.sniff_image_bytes(WEBP_HEAD) == ("image/webp", "webp")

    def test_garbage_and_short(self):
        assert im.sniff_image_bytes(b"hello world!") is None
        assert im.sniff_image_bytes(b"\x89PN") is None
        assert im.sniff_image_bytes(b"") is None
        assert im.sniff_image_bytes(None) is None


class TestIsWithinRoot:
    def test_inside(self, tmp_path):
        assert im.is_within_root(str(tmp_path), str(tmp_path / "a.png")) is True

    def test_escape(self, tmp_path):
        assert im.is_within_root(str(tmp_path), str(tmp_path / ".." / "x")) is False


class TestResolveMediaDir:
    def test_default(self):
        assert im.resolve_media_dir({}) == im.DEFAULT_MEDIA_DIR

    def test_env_override(self):
        assert im.resolve_media_dir({"ZALOBOT_MEDIA_DIR": "/tmp/z"}) == "/tmp/z"


class TestDownloadPhoto:
    URL = "https://zalo.example/photo/1.jpg"

    def test_valid_png(self, tmp_path):
        payload = PNG_HEAD + b"\x01" * 100
        dl = im.download_photo(self.URL, str(tmp_path), max_bytes=10_000,
                               message_id="msg.001", opener=fake_opener(payload))
        assert dl is not None
        assert dl.mime_type == "image/png"
        assert dl.local_path.endswith(".png")  # ext theo magic, không theo URL .jpg
        assert dl.size == len(payload)
        assert os.path.isfile(dl.local_path)
        assert im.is_within_root(str(tmp_path), dl.local_path)

    def test_over_cap_aborts_and_cleans_tmp(self, tmp_path):
        payload = PNG_HEAD + b"\x01" * 5000
        dl = im.download_photo(self.URL, str(tmp_path), max_bytes=1000,
                               message_id="m2", opener=fake_opener(payload))
        assert dl is None
        assert os.listdir(str(tmp_path)) == []  # không còn file tạm

    def test_non_image_rejected(self, tmp_path):
        dl = im.download_photo(self.URL, str(tmp_path), max_bytes=10_000,
                               message_id="m3",
                               opener=fake_opener(b"<html>not an image</html>" * 4))
        assert dl is None
        assert os.listdir(str(tmp_path)) == []

    def test_bad_url_rejected(self, tmp_path):
        for bad in ("", "ftp://x/a.png", "/local/path.png"):
            assert im.download_photo(bad, str(tmp_path), 10_000) is None

    def test_message_id_sanitized(self, tmp_path):
        payload = JPEG_HEAD + b"\x01" * 10
        dl = im.download_photo(self.URL, str(tmp_path), max_bytes=10_000,
                               message_id="../../etc/passwd",
                               opener=fake_opener(payload))
        assert dl is not None
        assert im.is_within_root(str(tmp_path), dl.local_path)

    def test_opener_error_returns_none(self, tmp_path):
        def boom(url):
            raise OSError("connection reset")

        dl = im.download_photo(self.URL, str(tmp_path), 10_000, opener=boom)
        assert dl is None

    def test_webp_sticker_payload(self, tmp_path):
        """Sticker Zalo thường là webp — phải tải và nhận diện được."""
        dl = im.download_photo(self.URL, str(tmp_path), max_bytes=10_000,
                               message_id="chat1.st9",
                               opener=fake_opener(WEBP_HEAD + b"\x01" * 20))
        assert dl is not None
        assert dl.mime_type == "image/webp"
        assert dl.local_path.endswith(".webp")

    def test_same_message_id_gets_distinct_paths(self, tmp_path):
        """message_id rỗng/trùng giữa các chat không được ghi đè ảnh của nhau."""
        a = im.download_photo(self.URL, str(tmp_path), 10_000, message_id="",
                              opener=fake_opener(PNG_HEAD + b"\x0a" * 10))
        b = im.download_photo(self.URL, str(tmp_path), 10_000, message_id="",
                              opener=fake_opener(JPEG_HEAD + b"\x0b" * 10))
        assert a is not None and b is not None
        assert a.local_path != b.local_path
        assert os.path.isfile(a.local_path) and os.path.isfile(b.local_path)
