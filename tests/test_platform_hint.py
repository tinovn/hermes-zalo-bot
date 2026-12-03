# -*- coding: utf-8 -*-
"""platform_hint không được gắn cứng thương hiệu người bán.

Plugin dùng chung cho nhiều dự án; vai/thương hiệu do persona (SOUL.md) của
từng deployment quyết định. Hint ghi "nhân viên tư vấn Tino" làm bot của dự
án khác (vd Palm City) tự xưng là nhân viên Tino. Cần gateway.* (chạy trên VPS
Hermes), thiếu thì skip.
"""
import importlib.util
import os
import sys

import pytest

pytest.importorskip("gateway.platforms.base")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _registered_kwargs():
    spec = importlib.util.spec_from_file_location(
        "zalobot_pkg_under_test", os.path.join(ROOT, "zalobot", "__init__.py"),
        submodule_search_locations=[os.path.join(ROOT, "zalobot")])
    pkg = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = pkg
    spec.loader.exec_module(pkg)
    seen = {}

    class Ctx:
        def register_platform(self, **kw):
            seen.update(kw)

    pkg.register(Ctx())
    return seen


def test_platform_hint_has_no_seller_brand():
    hint = _registered_kwargs()["platform_hint"]
    assert "tư vấn tino" not in hint.lower()
    assert "nhân viên tư vấn" in hint  # vẫn giữ vai, chỉ bỏ thương hiệu
