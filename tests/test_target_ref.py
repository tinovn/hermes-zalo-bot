# -*- coding: utf-8 -*-
"""Gửi tới chat id thô (`zalobot:zgr-…`, `zalobot:<uid>`) không phụ thuộc channel directory.

Không có parse_target_ref_fn, Hermes chỉ tìm chat trong channel_directory.json (dựng lại mỗi
5 phút): nhóm mới tạo → "Could not resolve 'zgr-…' on zalobot" cho tới lần dựng kế tiếp
(báo lead/cron vào nhóm mới thất bại). Cần gateway.* (chạy trên VPS Hermes).
"""
import importlib.util
import os
import sys

import pytest

pytest.importorskip("gateway.platforms.base")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _register():
    spec = importlib.util.spec_from_file_location(
        "zalobot_target_under_test", os.path.join(ROOT, "zalobot", "__init__.py"),
        submodule_search_locations=[os.path.join(ROOT, "zalobot")])
    pkg = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = pkg
    spec.loader.exec_module(pkg)
    seen = {}

    class Ctx:
        def register_platform(self, **kw):
            from gateway.platform_registry import PlatformEntry, platform_registry
            platform_registry.register(PlatformEntry(**kw))
            seen.update(kw)

    pkg.register(Ctx())
    return seen


def test_raw_chat_ids_resolve_without_directory(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))  # channel directory rỗng
    kw = _register()
    parse = kw["parse_target_ref_fn"]
    assert parse("zgr-b305d91c6872812cd863") == ("zgr-b305d91c6872812cd863", None)
    assert parse("1ac6e6b2a5f04cae15e1") == ("1ac6e6b2a5f04cae15e1", None)
    assert parse("Trần Bình") is None and parse("#sales") is None  # tên → để directory xử lý
    from gateway.outbound.targets import resolve_send_target
    chat_id, _thread, err = resolve_send_target("zalobot", "zgr-b305d91c6872812cd863")
    assert (chat_id, err) == ("zgr-b305d91c6872812cd863", None)
