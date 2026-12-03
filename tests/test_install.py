# -*- coding: utf-8 -*-
"""install.sh phải chép ĐỦ mọi module của zalobot/.

adapter.py import outbound_media/inbound_media — thiếu file nào là plugin
không nạp được (FileNotFoundError lúc register). Danh sách file lấy từ chính
thư mục zalobot/, nên thêm module mới mà quên install.sh là test đỏ.
"""
import os
import subprocess
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "zalobot")


def test_install_copies_every_plugin_file():
    expected = {f for f in os.listdir(SRC)
                if f.endswith(".py") or f == "plugin.yaml"}
    with tempfile.TemporaryDirectory() as home:
        subprocess.run(["bash", os.path.join(ROOT, "install.sh")], check=True,
                       env={**os.environ, "HERMES_HOME": home},
                       stdout=subprocess.DEVNULL)
        installed = set(os.listdir(os.path.join(home, "plugins", "zalobot")))
    assert expected - installed == set()
