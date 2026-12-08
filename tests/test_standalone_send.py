# -*- coding: utf-8 -*-
"""standalone_sender_fn: gửi tin khi không có adapter sống trong cùng tiến trình
(`hermes send --to zalobot:<chat>`, cron chạy riêng). Thiếu nó Hermes báo
"No live adapter for platform 'zalobot'". Cần gateway.* (chạy trên VPS Hermes).
"""
import asyncio
import importlib.util
import json
import os
import sys

import pytest

pytest.importorskip("gateway.platforms.base")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load():
    spec = importlib.util.spec_from_file_location(
        "zalobot_standalone_under_test", os.path.join(ROOT, "zalobot", "__init__.py"),
        submodule_search_locations=[os.path.join(ROOT, "zalobot")])
    pkg = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = pkg
    spec.loader.exec_module(pkg)
    seen = {}

    class Ctx:
        # Như PluginContext thật: đăng ký vào registry để Platform("zalobot") hợp lệ.
        def register_platform(self, **kw):
            from gateway.platform_registry import PlatformEntry, platform_registry
            platform_registry.register(PlatformEntry(**kw))
            seen.update(kw)

    pkg.register(Ctx())
    return sys.modules[spec.name + ".adapter"], seen


def test_registers_standalone_sender_that_chunks(monkeypatch):
    adapter_mod, kw = _load()
    sender = kw["standalone_sender_fn"]
    monkeypatch.setenv("ZALOBOT_TOKEN", "t")
    sent = []

    def fake_api(self, method, body, timeout=30):
        sent.append((method, body))
        return json.dumps({"ok": True, "result": {"message_id": str(len(sent))}}).encode()

    monkeypatch.setattr(adapter_mod.ZaloBotAdapter, "_api", fake_api)
    msg = ("a" * 1500 + "\n") * 2  # 3002 ký tự > giới hạn 2000 của Zalo
    res = asyncio.run(sender(None, "zgr-1", msg))
    assert res == {"success": True, "message_id": "2"}
    assert [m for m, _ in sent] == ["sendMessage", "sendMessage"]
    assert all(b["chat_id"] == "zgr-1" and len(b["text"]) <= 2000 for _, b in sent)
    assert "".join(b["text"] for _, b in sent).replace("\n", "") == "a" * 3000


def test_standalone_sender_reports_api_error(monkeypatch):
    adapter_mod, kw = _load()
    monkeypatch.setenv("ZALOBOT_TOKEN", "t")
    monkeypatch.setattr(adapter_mod.ZaloBotAdapter, "_api",
                        lambda self, m, b, timeout=30: b'{"ok": false, "description": "bad chat"}')
    assert asyncio.run(kw["standalone_sender_fn"](None, "x", "hi")) == {"error": "bad chat"}


def test_cron_preflight_sees_platform_configured(monkeypatch):
    """Preflight cron hỏi gateway_config.get_connected_platforms(): cần config_connected_fn
    (có token = đã cấu hình), không phụ thuộc adapter sống trong tiến trình."""
    _, kw = _load()
    monkeypatch.setenv("ZALOBOT_TOKEN", "t")
    assert kw["config_connected_fn"](None) is True
    monkeypatch.delenv("ZALOBOT_TOKEN")
    assert kw["config_connected_fn"](None) is False
    from gateway.config import Platform, PlatformConfig, GatewayConfig
    monkeypatch.setenv("ZALOBOT_TOKEN", "t")
    cfg = GatewayConfig(platforms={Platform("zalobot"): PlatformConfig(enabled=True)})
    assert Platform("zalobot") in cfg.get_connected_platforms()


def test_standalone_sender_needs_token(monkeypatch):
    _, kw = _load()
    monkeypatch.delenv("ZALOBOT_TOKEN", raising=False)
    assert "error" in asyncio.run(kw["standalone_sender_fn"](None, "x", "hi"))


def test_live_send_chunks_long_replies(monkeypatch):
    # Trả lời trong chat đi thẳng adapter.send (không qua standalone sender):
    # 3145 ký tự gửi nguyên khối → Zalo "The text must not exceed 2000 characters".
    adapter_mod, _ = _load()
    monkeypatch.setenv("ZALOBOT_TOKEN", "t")
    sent = []

    def fake_api(self, method, body, timeout=30):
        sent.append(body["text"])
        return json.dumps({"ok": True, "result": {"message_id": str(len(sent))}}).encode()

    monkeypatch.setattr(adapter_mod.ZaloBotAdapter, "_api", fake_api)
    adapter = adapter_mod.ZaloBotAdapter(None)
    assert adapter.splits_long_messages is True
    res = asyncio.run(adapter.send("zgr-1", ("b" * 1500 + "\n") * 3))
    assert res.success and res.message_id == "3"
    assert len(sent) == 3 and all(len(t) <= 2000 for t in sent)
