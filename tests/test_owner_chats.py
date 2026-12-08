# -*- coding: utf-8 -*-
"""ZALOBOT_OWNER_CHATS: lệnh "/..." chỉ có hiệu lực trong các chat owner.

Hermes chỉ phân quyền slash command theo loại chat (DM / nhóm), không theo từng nhóm:
owner có quyền admin trong nhóm thì gõ lệnh được ở MỌI nhóm (vd nhóm sale). Adapter bỏ
dấu "/" đầu tin ở chat không nằm trong danh sách → gateway xử lý như tin thường.
Cần gateway.* (chạy trên VPS Hermes).
"""
import importlib.util
import os
import sys

import pytest

pytest.importorskip("gateway.platforms.base")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _adapter(monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "zalobot_owner_under_test", os.path.join(ROOT, "zalobot", "__init__.py"),
        submodule_search_locations=[os.path.join(ROOT, "zalobot")])
    pkg = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = pkg
    spec.loader.exec_module(pkg)

    class Ctx:
        def register_platform(self, **kw):
            from gateway.platform_registry import PlatformEntry, platform_registry
            platform_registry.register(PlatformEntry(**kw))

    pkg.register(Ctx())
    mod = sys.modules[spec.name + ".adapter"]
    a = mod.ZaloBotAdapter(None)
    seen = []
    monkeypatch.setattr(a, "_spawn", lambda coro: None)
    monkeypatch.setattr(a, "_safe_handle", lambda ev: seen.append(ev.text))
    monkeypatch.setattr(a, "_handle_image_update",
                        lambda src, caption, photo: seen.append(("img", caption)))
    return a, seen


def _text(chat, text, chat_type="GROUP"):
    return {"result": {"event_name": "message.text.received", "message": {
        "chat": {"id": chat, "chat_type": chat_type}, "from": {"id": "u1", "display_name": "A"},
        "text": text, "message_id": "m1"}}}


def test_commands_only_in_owner_chats(monkeypatch):
    monkeypatch.setenv("ZALOBOT_OWNER_CHATS", "zgr-owner, ownerdm")
    a, seen = _adapter(monkeypatch)
    a._process_update(_text("zgr-owner", "/model gpt"))
    a._process_update(_text("ownerdm", "/new", chat_type="PRIVATE"))
    a._process_update(_text("zgr-sales", "/model gpt"))
    a._process_update(_text("khach", "  //new", chat_type="PRIVATE"))
    a._process_update(_text("zgr-sales", "chào em"))
    a._process_update(_text("zgr-sales", "/"))  # chỉ còn rỗng → bỏ, không gửi agent
    assert seen == ["/model gpt", "/new", "model gpt", "new", "chào em"]


def test_image_caption_command_neutralized(monkeypatch):
    monkeypatch.setenv("ZALOBOT_OWNER_CHATS", "zgr-owner")
    a, seen = _adapter(monkeypatch)
    msg = {"chat": {"id": "zgr-sales", "chat_type": "GROUP"}, "from": {"id": "u1"},
           "caption": "/model x", "photo_url": "https://x/y.jpg", "message_id": "m2"}
    a._process_update({"result": {"event_name": "message.image.received", "message": msg}})
    assert seen == [("img", "model x")]


def test_unset_keeps_previous_behaviour(monkeypatch):
    monkeypatch.delenv("ZALOBOT_OWNER_CHATS", raising=False)
    a, seen = _adapter(monkeypatch)
    a._process_update(_text("zgr-sales", "/model gpt"))
    assert seen == ["/model gpt"]
