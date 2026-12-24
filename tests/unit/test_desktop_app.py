import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

spec = importlib.util.spec_from_file_location("rcai_desktop", Path(__file__).parents[2] / "scripts" / "desktop.py")
desktop = importlib.util.module_from_spec(spec)
spec.loader.exec_module(desktop)


def test_only_one_copy_can_use_the_data_folder(tmp_path):
    first = desktop.lock(tmp_path)
    assert first and desktop.lock(tmp_path) is None
    first.close()
    again = desktop.lock(tmp_path)
    assert again
    again.close()


def test_key_is_created_once_and_missing_password_store_is_survived(monkeypatch):
    saved = {}
    monkeypatch.setitem(sys.modules, "keyring", SimpleNamespace(
        get_password=lambda s, n: saved.get((s, n)), set_password=lambda s, n, v: saved.update({(s, n): v})))
    key = desktop.secret_key("t")
    assert key and desktop.secret_key("t") == key

    def broken(*_):
        raise RuntimeError("no store")
    monkeypatch.setitem(sys.modules, "keyring", SimpleNamespace(get_password=broken))
    assert desktop.secret_key("t") is None


def test_a_busy_port_falls_back_to_a_free_one():
    a, b = desktop.free_socket(), desktop.free_socket()
    assert a.getsockname()[1] != b.getsockname()[1]
    a.close()
    b.close()
