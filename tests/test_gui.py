import threading
import time

import pytest

import dl24p_control.client as client_module
from fake_dl24 import FakeDL24


@pytest.fixture
def gui(monkeypatch):
    import dl24_gui
    dev = FakeDL24()
    monkeypatch.setattr(client_module, "BleakClient", dev.bleak_client)
    http = dl24_gui.app.test_client()
    base = "http://127.0.0.1:8765"
    post = lambda name, **body: http.post(f"/api/{name}", json=body, base_url=base)
    status = lambda: http.get("/api/status", base_url=base).json
    yield dev, post, status, http
    dl24_gui.CTL.call(dl24_gui.CTL.disconnect())


def test_mppt_stop_turns_off(gui):
    dev, post, status, _ = gui
    assert post("connect", address="x").json["ok"]
    assert post("mppt").json["ok"]
    time.sleep(1.5)
    s = status()
    assert s["mode"] == "MPPT" and len(s["chart"]) > 0 and dev.on
    post("stop")
    assert not dev.on and status()["mode"] == "idle"
    post("disconnect")
    s = status()
    assert not s["connected"] and s["reading"] is None


def test_rapid_clicks_use_one_connection(gui):
    dev, post, status, _ = gui
    dev.connect_delay = 0.5
    import dl24_gui
    base = "http://127.0.0.1:8765"
    def click():
        dl24_gui.app.test_client().post("/api/connect", json={"address": "x"}, base_url=base)
    threads = [threading.Thread(target=click) for _ in range(3)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    post("monitor")
    post("mppt")
    assert dev.max_connections == 1


def test_errors_and_foreign_pages(gui):
    dev, post, status, http = gui
    assert post("on").status_code == 400
    assert post("connect", address="x").json["ok"]
    assert "ikke et tal" in post("mppt", step="abc").json["error"]
    assert not dev.on
    assert http.post("/api/on", data="x", base_url="http://127.0.0.1:8765").status_code == 415
    assert http.post("/api/on", json={}, base_url="http://evil.example").status_code == 403


def test_busy_port_is_skipped():
    import socket
    import dl24_gui
    first = dl24_gui.free_port()
    with socket.socket() as other:
        other.bind(("127.0.0.1", first))
        other.listen()
        assert dl24_gui.free_port() > first
